"""Function blocks from which process models are assembled.

Each block has named input ports, parameters and one output.  Blocks with
``direct = False`` compute their output from stored state only, so they may be
used to close a loop.  All times are in minutes.
"""
from __future__ import annotations

import ast
import math
import operator
import random

REGISTRY: dict[str, type["Block"]] = {}


def register(name, group, ports, **params):
    def deco(cls):
        cls.type, cls.group, cls.ports, cls.defaults = name, group, tuple(ports), params
        REGISTRY[name] = cls
        return cls
    return deco


class Block:
    direct = True       # output depends on the present input
    choices: dict = {}  # string-valued parameters and their options
    default_in = 0.0    # value of an unconnected port

    def __init__(self, bid, params, rng):
        unknown = set(params) - set(self.defaults)
        if unknown:
            raise ValueError(f"block '{bid}': unknown parameter(s) {', '.join(sorted(unknown))}")
        self.id, self.rng = bid, rng
        self.p = dict(self.defaults)
        for k, v in params.items():
            self.set(k, v)
        self.reset()

    def set(self, key, value):
        if key not in self.defaults:
            raise ValueError(f"block '{self.id}' has no parameter '{key}'")
        if isinstance(self.defaults[key], str):
            value = str(value)
            if key in self.choices and value not in self.choices[key]:
                raise ValueError(f"{self.id}.{key} must be one of {', '.join(self.choices[key])}")
        else:
            value = float(value)
            if not math.isfinite(value):
                raise ValueError(f"{self.id}.{key} must be a finite number")
        old = self.p.get(key)
        self.p[key] = value
        try:
            self.changed(key)
        except ValueError:
            self.p[key] = old
            raise

    def changed(self, key): ...
    def reset(self): ...
    def out(self, u): raise NotImplementedError
    def update(self, u, dt): ...

    def steady(self, u):
        """Output once everything has settled; also loads the block's state."""
        return self.out(u)


class Multi(Block):
    default_in = None


# ------------------------------------------------------------------ algebra
@register("constant", "Math", [], value=0.0)
class Constant(Block):
    def out(self, u): return self.p["value"]


@register("gain", "Math", ["in"], gain=1.0, bias=0.0)
class Gain(Block):
    def out(self, u): return self.p["gain"] * u[0] + self.p["bias"]


@register("sum", "Math", "abcd", ka=1.0, kb=1.0, kc=1.0, kd=1.0, bias=0.0)
class Sum(Multi):
    def out(self, u):
        p, y = self.p, self.p["bias"]
        for x, k in zip(u, ("ka", "kb", "kc", "kd")):
            if x is not None:
                y += p[k] * x
        return y


@register("multiply", "Math", "abcd", gain=1.0)
class Multiply(Multi):
    def out(self, u):
        y = self.p["gain"]
        for x in u:
            if x is not None:
                y *= x
        return y


@register("divide", "Math", ["num", "den"], gain=1.0)
class Divide(Block):
    def out(self, u):
        d = u[1]
        if abs(d) < 1e-9:
            d = math.copysign(1e-9, d)
        return self.p["gain"] * u[0] / d


@register("limit", "Math", ["in"], low=0.0, high=100.0)
class Limit(Block):
    def out(self, u): return max(self.p["low"], min(self.p["high"], u[0]))


@register("minimum", "Math", "abcd")
class Minimum(Multi):
    def out(self, u): return min((x for x in u if x is not None), default=0.0)


@register("maximum", "Math", "abcd")
class Maximum(Multi):
    def out(self, u): return max((x for x in u if x is not None), default=0.0)


@register("polynomial", "Math", ["in"], c0=0.0, c1=1.0, c2=0.0, c3=0.0)
class Polynomial(Block):
    def out(self, u):
        p, x = self.p, u[0]
        return p["c0"] + x * (p["c1"] + x * (p["c2"] + x * p["c3"]))


@register("table", "Math", ["in"], points="0,0; 100,100")
class Table(Block):
    """Piecewise-linear curve given as ``x,y; x,y; ...``."""
    def changed(self, key):
        try:
            pts = sorted(tuple(map(float, s.split(","))) for s in self.p["points"].split(";") if s.strip())
            ok = len(pts) >= 2 and all(len(q) == 2 for q in pts) and all(a[0] < b[0] for a, b in zip(pts, pts[1:]))
        except ValueError:
            ok = False
        if not ok:
            raise ValueError(f"{self.id}: points must look like '0,0; 50,20; 100,100' with increasing x")
        self.pts = pts

    def reset(self): self.changed("points")

    def out(self, u):
        x, pts = u[0], self.pts
        if x <= pts[0][0]:
            return pts[0][1]
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            if x <= x1:
                return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
        return pts[-1][1]


_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
_CMP = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge}
_FUN = {"sqrt": (1, lambda x: math.sqrt(max(0.0, x))), "exp": (1, lambda x: math.exp(min(700.0, x))),
        "ln": (1, lambda x: math.log(max(1e-300, x))), "log10": (1, lambda x: math.log10(max(1e-300, x))),
        "sin": (1, math.sin), "cos": (1, math.cos), "tanh": (1, math.tanh), "asinh": (1, math.asinh),
        "abs": (1, abs), "min": (2, min), "max": (2, max)}


def compile_expression(text, names):
    """Turn arithmetic text into a function without using eval()."""
    try:
        tree = ast.parse(text.replace("^", "**"), mode="eval").body
    except (SyntaxError, ValueError, RecursionError):
        raise ValueError(f"cannot read expression '{text}'") from None

    def power(a, b):
        r = a ** b if a >= 0 or float(b).is_integer() else 0.0
        return max(-1e300, min(1e300, r))

    def build(n, depth=0):
        if depth > 60:
            raise ValueError("expression is too deeply nested")
        sub = lambda m: build(m, depth + 1)
        if isinstance(n, ast.Constant) and type(n.value) in (int, float):
            c = float(n.value)
            return lambda u: c
        if isinstance(n, ast.Name) and n.id in names:
            i = names.index(n.id)
            return lambda u: u[i]
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
            f, s = sub(n.operand), -1.0 if isinstance(n.op, ast.USub) else 1.0
            return lambda u: s * f(u)
        if isinstance(n, ast.BinOp) and (type(n.op) in _BIN or isinstance(n.op, ast.Pow)):
            f, g, op = sub(n.left), sub(n.right), _BIN.get(type(n.op), power)
            return lambda u: op(f(u), g(u))
        if isinstance(n, ast.Compare) and len(n.ops) == 1 and type(n.ops[0]) in _CMP:
            f, g, op = sub(n.left), sub(n.comparators[0]), _CMP[type(n.ops[0])]
            return lambda u: 1.0 if op(f(u), g(u)) else 0.0
        if isinstance(n, ast.IfExp):
            c, f, g = sub(n.test), sub(n.body), sub(n.orelse)
            return lambda u: f(u) if c(u) else g(u)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FUN and not n.keywords:
            count, fn = _FUN[n.func.id]
            if len(n.args) < count or (count == 1 and len(n.args) > 1):
                raise ValueError(f"wrong number of arguments for {n.func.id}()")
            args = [sub(a) for a in n.args]
            return lambda u: fn(*[a(u) for a in args])
        raise ValueError(f"'{ast.unparse(n)}' is not allowed in an expression")
    return build(tree)


@register("expression", "Math", "abcdef", formula="a")
class Expression(Block):
    def changed(self, key): self.fn = compile_expression(self.p["formula"], self.ports)
    def reset(self): self.changed("formula")

    def out(self, u):
        try:
            return float(self.fn(u))
        except (ZeroDivisionError, OverflowError, ValueError):
            return 0.0


# ----------------------------------------------------------------- dynamics
@register("lag", "Dynamics", ["in", "tau"], gain=1.0, tau=1.0)
class Lag(Block):
    """First-order lag. Wire ``tau`` to vary the time constant."""
    direct, default_in = False, None

    def reset(self): self.x = 0.0
    def out(self, u): return self.x

    def update(self, u, dt):
        tau = self.p["tau"] if u[1] is None else u[1]
        k = 1.0 - math.exp(-dt / tau) if tau > 1e-6 else 1.0
        self.x += k * (self.p["gain"] * (u[0] or 0.0) - self.x)

    def steady(self, u):
        self.x = self.p["gain"] * (u[0] or 0.0)
        return self.x


@register("deadtime", "Dynamics", ["in", "theta"], theta=1.0)
class DeadTime(Block):
    """Transport delay, up to 20 000 steps. Wire ``theta`` to vary it."""
    direct, default_in, SIZE = False, None, 20000

    def reset(self): self.buf, self.y, self.i = [0.0], 0.0, 0
    def out(self, u): return self.y

    def update(self, u, dt):
        theta = self.p["theta"] if u[1] is None else u[1]
        buf, n = self.buf, min(self.SIZE - 2, max(1.0, theta / dt))
        need = int(n) + 2
        if len(buf) < need:      # grow, repeating the oldest sample
            buf = buf[self.i:] + buf[:self.i]
            self.buf = buf = [buf[0]] * (2 * need - len(buf)) + buf
            self.i = 0
        size = len(buf)
        buf[self.i] = u[0] or 0.0
        self.i = (self.i + 1) % size
        k = int(n)
        a, b = buf[(self.i - k) % size], buf[(self.i - k - 1) % size]
        self.y = a + (n - k) * (b - a)

    def steady(self, u):
        self.y = u[0] or 0.0
        self.buf = [self.y] * len(self.buf)
        return self.y


@register("integrator", "Dynamics", ["in"], gain=1.0, initial=50.0, low=-1e9, high=1e9)
class Integrator(Block):
    direct = False
    def reset(self): self.x = self.p["initial"]
    def out(self, u): return self.x

    def update(self, u, dt):
        self.x = max(self.p["low"], min(self.p["high"], self.x + self.p["gain"] * u[0] * dt))

    def steady(self, u): return self.x


@register("lead-lag", "Dynamics", ["in"], gain=1.0, lead=1.0, lag=2.0)
class LeadLag(Block):
    def reset(self): self.x = 0.0

    def out(self, u):
        r = self.p["lead"] / max(1e-6, self.p["lag"])
        return self.p["gain"] * (r * u[0] + (1 - r) * self.x)

    def update(self, u, dt): self.x += (1 - math.exp(-dt / max(1e-6, self.p["lag"]))) * (u[0] - self.x)

    def steady(self, u):
        self.x = u[0]
        return self.p["gain"] * u[0]


@register("second-order", "Dynamics", ["in"], gain=1.0, tau=2.0, damping=0.5)
class SecondOrder(Block):
    direct = False
    def reset(self): self.x = self.v = 0.0
    def out(self, u): return self.x

    def update(self, u, dt):
        tau = max(1e-3, self.p["tau"])
        n = max(1, math.ceil(dt * 10 * max(1.0, self.p["damping"]) / tau))
        h = dt / n
        for _ in range(n):
            self.v += h * ((self.p["gain"] * u[0] - self.x) / tau**2 - 2 * self.p["damping"] / tau * self.v)
            self.x += h * self.v

    def steady(self, u):
        self.x, self.v = self.p["gain"] * u[0], 0.0
        return self.x


@register("rate-limit", "Dynamics", ["in"], rate=10.0)
class RateLimit(Block):
    direct = False
    def reset(self): self.x = 0.0
    def out(self, u): return self.x

    def update(self, u, dt):
        m = abs(self.p["rate"]) * dt
        self.x += max(-m, min(m, u[0] - self.x))

    def steady(self, u):
        self.x = u[0]
        return self.x


@register("valve", "Dynamics", ["in"], characteristic="linear", rangeability=50.0, tau=0.1, fail="closed",
          stiction=0.0, backlash=0.0, stuck=0.0, max_flow=100.0)
class Valve(Block):
    """Actuator and valve: 0-100 % signal in, flow (0-max_flow) out."""
    direct = False
    choices = {"characteristic": ("linear", "equal-percent", "quick-opening"), "fail": ("closed", "open")}
    def reset(self): self.stem = self.x = 0.0

    def target(self, u):
        s = max(0.0, min(100.0, u[0]))
        return 100.0 - s if self.p["fail"] == "open" else s

    def flow(self):
        f, c = self.x / 100.0, self.p["characteristic"]
        if c == "equal-percent":
            r = max(1.01, self.p["rangeability"])
            f = (r ** f - 1) / (r - 1)
        elif c == "quick-opening":
            f = math.sqrt(max(0.0, f))
        return self.p["max_flow"] * f

    def out(self, u): return self.flow()

    def update(self, u, dt):
        if self.p["stuck"] < 0.5:
            t, half = self.target(u), self.p["backlash"] / 2
            if half > 0:
                t = self.stem if abs(t - self.stem) <= half else t - math.copysign(half, t - self.stem)
            if abs(t - self.stem) > self.p["stiction"]:
                self.stem = t
        tau = self.p["tau"]
        self.x += (1 - math.exp(-dt / tau) if tau > 1e-6 else 1.0) * (self.stem - self.x)

    def steady(self, u):
        self.stem = self.x = self.target(u)
        return self.flow()


# -------------------------------------------------------------------- logic
@register("compare", "Logic", ["a", "b"], operator=">", threshold=0.0, deadband=0.0)
class Compare(Block):
    """Output 1 when ``a OP (b + threshold)``, with an optional deadband."""
    choices = {"operator": (">", "<")}
    def reset(self): self.on = False

    def out(self, u):
        d = u[0] - u[1] - self.p["threshold"]
        if self.p["operator"] == "<":
            d = -d
        return 1.0 if d > (-self.p["deadband"] if self.on else 0.0) else 0.0

    def update(self, u, dt): self.on = self.out(u) > 0.5


def _logic(name, fn):
    @register(name, "Logic", "abcd")
    class Gate(Multi):
        def out(self, u): return 1.0 if fn([x > 0.5 for x in u if x is not None]) else 0.0


_logic("and", all)
_logic("or", any)
_logic("nand", lambda x: not all(x))
_logic("nor", lambda x: not any(x))
_logic("xor", lambda x: sum(x) % 2 == 1)


@register("not", "Logic", ["in"])
class Not(Block):
    def out(self, u): return 0.0 if u[0] > 0.5 else 1.0


@register("switch", "Logic", ["select", "on", "off"])
class Switch(Block):
    def out(self, u): return u[1] if u[0] > 0.5 else u[2]


@register("latch", "Logic", ["set", "reset"])
class Latch(Block):
    direct = False
    def reset(self): self.q = 0.0
    def out(self, u): return self.q

    def update(self, u, dt):
        if u[1] > 0.5:
            self.q = 0.0
        elif u[0] > 0.5:
            self.q = 1.0

    def steady(self, u): return self.q


@register("on-delay", "Logic", ["in"], delay=1.0)
class OnDelay(Block):
    direct = False
    def reset(self): self.t = 0.0
    def out(self, u): return 1.0 if self.t >= self.p["delay"] and self.t > 0 else 0.0
    def update(self, u, dt): self.t = self.t + dt if u[0] > 0.5 else 0.0
    def steady(self, u): return self.out(u)


# ------------------------------------------------------------------ sources
@register("noise", "Sources", [], amplitude=1.0, tau=0.0)
class Noise(Block):
    """Gaussian noise (standard deviation = amplitude), optionally smoothed."""
    direct = False
    def reset(self): self.x = 0.0
    def out(self, u): return self.x * self.p["amplitude"]

    def update(self, u, dt):
        a = math.exp(-dt / self.p["tau"]) if self.p["tau"] > 1e-6 else 0.0
        self.x = a * self.x + math.sqrt(1 - a * a) * self.rng.gauss(0, 1)

    def steady(self, u):
        self.x = 0.0
        return 0.0


@register("sine", "Sources", [], amplitude=1.0, period=10.0, bias=0.0)
class Sine(Block):
    direct = False
    def reset(self): self.t = 0.0
    def out(self, u): return self.p["bias"] + self.p["amplitude"] * math.sin(2 * math.pi * self.t)
    def update(self, u, dt): self.t = (self.t + dt / max(1e-3, self.p["period"])) % 1.0
    def steady(self, u): return self.out(u)


def catalogue():
    """Describe every block type for the graphical builder."""
    return {n: {"group": c.group, "ports": list(c.ports), "params": c.defaults,
                "choices": {k: list(v) for k, v in c.choices.items()}, "doc": (c.__doc__ or "").strip()}
            for n, c in REGISTRY.items()}
