"""Control strategies: how controllers, signals and valves are connected."""
from __future__ import annotations

import math
from collections import deque

from .mpc import MPC
from .pid import PID, clamp, number

STRATEGIES: dict[str, type["Strategy"]] = {}
LOADS = ("LOAD1", "LOAD2")
SIGNALS = ("LOAD1", "LOAD2", "PV2", "PV3", "PV4")


def strategy(key, title, loops, doc, **params):
    def deco(cls):
        cls.key, cls.title, cls.loop_names, cls.doc, cls.defaults = key, title, loops, doc, params
        STRATEGIES[key] = cls
        return cls
    return deco


class Dynamics:
    """Gain-free lead/lag plus dead time for feedforward and decoupling."""
    def __init__(self): self.x, self.q = None, deque()

    def __call__(self, u, lead, lag, theta, dt):
        n = min(20000, int(round(theta / dt)))
        self.q.append(u)
        while len(self.q) > n + 1:
            self.q.popleft()
        u = self.q[0]
        if self.x is None:
            self.x = u
        lag = max(lag, 1e-6)
        y = u if lead == lag else lead / lag * u + (1 - lead / lag) * self.x
        self.x += (1 - math.exp(-dt / lag)) * (u - self.x)
        return y


class Model:
    """First-order-plus-dead-time internal model."""
    def __init__(self): self.x = None

    def predict(self, K, tau, theta, dt, u):
        """(undelayed, delayed) response given the output presently applied."""
        if self.x is None:
            self.x, self.q = K * u, deque()
        self.x += (1 - math.exp(-dt / max(1e-6, tau))) * (K * u - self.x)
        self.q.append(self.x)
        n = min(20000, int(round(theta / dt)))
        while len(self.q) > n + 1:
            self.q.popleft()
        return self.x, self.q[0]


class Strategy:
    choices: dict = {}
    uses_mv2 = False
    needs_pv = 1
    LOOP_PV = (0, 1)
    is_mpc = False

    def __init__(self, dt):
        self.dt = dt
        self.p = {k: v for k, v in self.defaults.items()}
        self.loops = [PID(n, self.LOOP_PV[i]) for i, n in enumerate(self.loop_names)]
        self.mv2_manual = 50.0
        self.setup()

    def setup(self): ...

    def set_param(self, k, v):
        if k not in self.defaults:
            raise ValueError(f"this strategy has no parameter '{k}'")
        d = self.defaults[k]
        if isinstance(d, bool):
            v = bool(v)
        elif isinstance(d, str):
            if v not in self.choices[k]:
                raise ValueError(f"{k} must be one of {', '.join(self.choices[k])}")
        else:
            v = number(v, k)
            if v < 0 and not k.startswith(("gain", "bias", "K", "d1", "d2")):
                raise ValueError(f"{k} cannot be negative")
            if k in ("horizon", "moves", "cvs", "mvs"):
                v = int(v)
        self.p[k] = v
        self.param_changed(k)

    def param_changed(self, k):
        for c in self.loops:
            if c.c["Ti"] > 0:
                c.rebalance = True

    def begin_at(self, mv, pv):
        """Take over bumplessly from the present valve positions."""
        self.mv2_manual = mv[1]
        for i, c in enumerate(self.loops):
            c.out = mv[min(i, 1)]
            c.sp = c.sp_work = pv[c.pv_index if c.pv_index < len(pv) else 0]

    def set_mode(self, i, mode):
        self.loops[i].set_mode(mode)

    def sig(self, name, ctx):
        kind, i = name[:-1], int(name[-1]) - 1
        if kind == "LOAD":
            return ctx["load"][i]
        return ctx["pv"][i] if i < len(ctx["pv"]) else 0.0

    def step(self, ctx):
        """ctx has pv [%], load [%], proc. Returns (MV1, MV2) signals."""
        raise NotImplementedError


@strategy("feedback", "Feedback", ["Controller"],
          "One controller reads PV1 and moves MV1. MV2, if the process has one, stays where you put it.")
class Feedback(Strategy):
    def step(self, ctx):
        c = self.loops[0]
        c.feedback(c.compute(ctx["pv"][0], self.dt))
        return c.signal, self.mv2_manual


@strategy("dual", "Dual feedback", ["Loop 1", "Loop 2"],
          "Two independent controllers: PV1 to MV1 and PV2 to MV2. Use it to see loop interaction.")
class Dual(Strategy):
    uses_mv2, needs_pv = True, 2

    def step(self, ctx):
        for i, c in enumerate(self.loops):
            c.feedback(c.compute(ctx["pv"][i], self.dt))
        return self.loops[0].signal, self.loops[1].signal


@strategy("ratio", "Ratio", ["Controlled flow"],
          "PV2 is the wild flow. In CAS the PV1 set point = ratio x PV2 + bias, in engineering units.",
          ratio=1.0, bias=0.0)
class Ratio(Strategy):
    needs_pv = 2
    def setup(self): self.loops[0].has_cas = True

    def step(self, ctx):
        c, pr = self.loops[0], ctx["proc"]
        if c.mode == "CAS":
            c.sp = clamp(pr.pct(0, self.p["ratio"] * pr.eng(1, ctx["pv"][1]) + self.p["bias"]),
                         c.c["sp_low"], c.c["sp_high"])
        c.feedback(c.compute(ctx["pv"][0], self.dt))
        return c.signal, self.mv2_manual


@strategy("cascade", "Cascade", ["Primary", "Secondary"],
          "The primary (PV1) output is the set point of the secondary (PV2), which moves MV1. "
          "Unless the secondary is in CAS, the primary tracks, so closing the cascade is bumpless.",
          dynamic_reset=False)
class Cascade(Strategy):
    needs_pv = 2
    def setup(self): self.loops[1].has_cas = True

    def begin_at(self, mv, pv):
        super().begin_at(mv, pv)
        self.loops[0].out, self.loops[1].out = pv[1], mv[0]

    def feedforward(self, ctx): return 0.0

    def step(self, ctx):
        a, b = self.loops
        remote = b.mode == "CAS"
        a.compute(ctx["pv"][0], self.dt, ff=self.feedforward(ctx), track=None if remote else b.sp)
        if remote:
            b.sp = clamp(a.out, b.c["sp_low"], b.c["sp_high"])
        b.feedback(b.compute(ctx["pv"][1], self.dt))
        # A saturated secondary, or dynamic reset, passes its PV back to the primary.
        stuck = b.out <= b.c["out_low"] + 1e-6 or b.out >= b.c["out_high"] - 1e-6
        a.feedback(b.pv if stuck or self.p["dynamic_reset"] else b.sp)
        return b.signal, self.mv2_manual


FF = dict(ff_on=True, source="LOAD1", gain=0.5, lead=0.0, lag=0.0, deadtime=0.0)


class FFMixin:
    choices = {"source": SIGNALS}
    def setup(self): self.dyn = Dynamics()

    def shaped(self, ctx):
        return self.dyn(self.sig(self.p["source"], ctx), self.p["lead"], self.p["lag"], self.p["deadtime"], self.dt)


@strategy("ff-add", "Feedforward (additive)", ["Controller"],
          "Adds gain x (dynamically shaped load) to the controller output. "
          "Ideal gain = -(load gain)/(valve gain); lead = process lag, lag = load lag.", **FF)
class FFAdd(FFMixin, Strategy):
    def step(self, ctx):
        c, x = self.loops[0], self.shaped(ctx)
        c.feedback(c.compute(ctx["pv"][0], self.dt, ff=self.p["gain"] * x if self.p["ff_on"] else 0.0))
        return c.signal, self.mv2_manual


@strategy("ff-multiply", "Feedforward (multiplicative)", ["Controller"],
          "Multiplies the controller output by 1 + gain x (load / reference - 1). Suits processes where the "
          "valve must move in proportion to throughput, such as heaters.", **{**FF, "gain": 1.0, "reference": 50.0})
class FFMul(FFMixin, Strategy):
    def step(self, ctx):
        c, x = self.loops[0], self.shaped(ctx)
        f = max(0.05, 1 + self.p["gain"] * (x / max(1.0, self.p["reference"]) - 1)) if self.p["ff_on"] else 1.0
        c.feedback(c.compute(ctx["pv"][0], self.dt, ffmul=f))
        return c.signal, self.mv2_manual


@strategy("cascade-ff", "Cascade + feedforward (3-element)", ["Primary", "Secondary"],
          "Cascade with a feedforward signal added to the primary output. With drum level, feedwater flow and "
          "steam flow this is classic three-element control.", **{**FF, "source": "PV3", "gain": 1.0, "dynamic_reset": False})
class CascadeFF(FFMixin, Cascade):
    def setup(self):
        FFMixin.setup(self)
        Cascade.setup(self)

    def feedforward(self, ctx):
        x = self.shaped(ctx)
        return self.p["gain"] * x if self.p["ff_on"] else 0.0


@strategy("override", "Override (selector)", ["Normal", "Constraint"],
          "Both controllers want MV1; a selector picks the lower (or higher) output. The unselected one is told "
          "what was used, so it stays ready to take over.", selector="low")
class Override(Strategy):
    needs_pv, choices = 2, {"selector": ("low", "high")}

    def begin_at(self, mv, pv):
        super().begin_at(mv, pv)
        for c in self.loops:
            c.out = mv[0]
        self.active = 0

    def step(self, ctx):
        outs = [c.compute(ctx["pv"][i], self.dt) for i, c in enumerate(self.loops)]
        pick = min if self.p["selector"] == "low" else max
        # A controller in MAN takes the selector out of service for the other.
        live = [i for i, c in enumerate(self.loops) if c.mode != "MAN"]
        self.active = pick(live or [0], key=lambda i: outs[i])
        used = outs[self.active]
        for i, c in enumerate(self.loops):
            c.feedback(used)
            if i != self.active and c.mode == "MAN":
                c.out = used
        return self.loops[self.active].signal, self.mv2_manual


DEC = dict(decouple=True, d12=0.0, lead12=0.0, lag12=0.0, delay12=0.0, d21=0.0, lead21=0.0, lag21=0.0, delay21=0.0)


class Decoupler(Strategy):
    uses_mv2, needs_pv, inverted = True, 2, False
    def setup(self): self.dyn, self.fresh = (Dynamics(), Dynamics()), True

    def param_changed(self, k):
        super().param_changed(k)
        self.fresh = True

    def seed(self):
        """Split each valve signal into controller and decoupler parts at steady state."""
        p, (a, b) = self.p, self.loops
        d12, d21 = (p["d12"], p["d21"]) if p["decouple"] else (0.0, 0.0)
        det = 1 - d12 * d21
        c1 = (a.out - d12 * b.out) / det if abs(det) > 1e-3 else a.out
        c2 = b.out - d21 * c1
        a.ff, b.ff, self.dyn, self.fresh = a.out - c1, b.out - c2, (Dynamics(), Dynamics()), False

    def step(self, ctx):
        p, (a, b) = self.p, self.loops
        if self.fresh or a.mode == b.mode == "MAN":
            self.seed()
        # What each decoupler sees: whole valve signals, or controller parts only.
        s1 = a.out if self.inverted else a.out - a.ff
        s2 = b.out if self.inverted else b.out - b.ff
        f1 = p["d12"] * self.dyn[0](s2, p["lead12"], p["lag12"], p["delay12"], self.dt)
        f2 = p["d21"] * self.dyn[1](s1, p["lead21"], p["lag21"], p["delay21"], self.dt)
        if not p["decouple"]:
            f1 = f2 = 0.0
        for c, x, f in ((a, ctx["pv"][0], f1), (b, ctx["pv"][1], f2)):
            c.feedback(c.compute(x, self.dt, ff=f))
        return a.signal, b.signal


@strategy("decouple", "Decoupling (forward)", ["Loop 1", "Loop 2"],
          "Each controller's own output is also sent through a decoupler to the other valve. "
          "d12 = -(PV1/MV2 gain)/(PV1/MV1 gain); d21 = -(PV2/MV1 gain)/(PV2/MV2 gain).", **DEC)
class ForwardDecoupler(Decoupler):
    pass


@strategy("decouple-inv", "Decoupling (inverted)", ["Loop 1", "Loop 2"],
          "Like forward decoupling, but fed by the final valve signals. The apparent process gains stay the same "
          "as without decoupling, and it copes with a valve in manual or at a limit.", **DEC)
class InvertedDecoupler(Decoupler):
    inverted = True


@strategy("split-range", "Split range", ["Controller"],
          "One controller, two valves. MV1 closes from 100 to 0 % as the output rises to the split point; "
          "MV2 opens from there to 100 %. The gap leaves both closed near the split.", split=50.0, gap=0.0)
class SplitRange(Strategy):
    uses_mv2 = True

    def begin_at(self, mv, pv):
        super().begin_at(mv, pv)
        s = self.p["split"]
        self.loops[0].out = s + mv[1] * (100 - s) / 100 if mv[1] >= mv[0] else s * (1 - mv[0] / 100)

    def step(self, ctx):
        c = self.loops[0]
        c.feedback(c.compute(ctx["pv"][0], self.dt))
        s, g, u = clamp(self.p["split"], 1, 99), self.p["gap"] / 2, c.signal
        return clamp(100 * (s - g - u) / max(1.0, s - g), 0, 100), clamp(100 * (u - s - g) / max(1.0, 100 - s - g), 0, 100)


@strategy("midrange", "Valve position control", ["Controller", "Position"],
          "The controller moves the small fast valve (MV1). The position controller slowly moves the big valve "
          "(MV2) to bring the small one back to its set point, usually 50 %.")
class MidRange(Strategy):
    uses_mv2 = True
    LOOP_PV = (0, -1)
    def setup(self): self.loops[1].configure({"action": "direct", "pv_tracking": False})

    def begin_at(self, mv, pv):
        a, b = self.loops
        a.out, b.out, a.sp, b.sp = mv[0], mv[1], pv[0], 50.0

    def step(self, ctx):
        a, b = self.loops
        a.feedback(a.compute(ctx["pv"][0], self.dt))
        b.feedback(b.compute(a.out, self.dt))
        return a.signal, b.signal


MODEL = dict(Km=1.0, tau=5.0, theta=2.0)


@strategy("smith", "Smith predictor", ["Controller"],
          "An internal model (gain Km, lag tau, dead time theta) removes the dead time from what the PID sees, so "
          "it can be tuned much tighter. Performance depends on model accuracy.", predictor=True, **MODEL)
class Smith(Strategy):
    def setup(self): self.model = Model()

    def step(self, ctx):
        c, p = self.loops[0], self.p
        now, late = self.model.predict(p["Km"], p["tau"], p["theta"], self.dt, c.out)
        shift = now - late if p["predictor"] else 0.0
        c.feedback(c.compute(ctx["pv"][0] + shift, self.dt))
        c.pv = ctx["pv"][0]            # the faceplate shows the measurement
        return c.signal, self.mv2_manual


class ModelBased(Strategy):
    """Controllers that borrow the PID faceplate but not its algorithm."""
    no_pid = True

    def step(self, ctx):
        c = self.loops[0]
        c.begin(ctx["pv"][0], self.dt)
        c.h = self.dt
        u = self.algorithm(c, c.sp_work - c.pv)
        if c.mode != "MAN" and u is not None:
            c.out = c.limit(u)
        return c.signal, self.mv2_manual


@strategy("imc", "Internal model control", ["Controller"],
          "The controller is the inverse of the internal model followed by a filter. One knob, lam, sets the "
          "closed-loop time constant.", lam=3.0, **MODEL)
class IMC(ModelBased):
    def setup(self): self.model, self.f = Model(), None

    def algorithm(self, c, error):
        p, K = self.p, self.p["Km"] or 1e-6
        _, late = self.model.predict(K, p["tau"], p["theta"], self.dt, c.out)
        v = (error + late) / K
        lam = max(p["lam"], 2 * self.dt)
        r = p["tau"] / lam
        if c.mode == "MAN" or self.f is None or c.rebalance:
            self.f = v if abs(1 - r) < 1e-6 else (c.out - r * v) / (1 - r)
            c.rebalance = False
        u = r * v + (1 - r) * self.f
        self.f += (1 - math.exp(-self.dt / lam)) * (v - self.f)
        return u


@strategy("dahlin", "Dahlin (sampled model-based)", ["Controller"],
          "A discrete controller that asks for a first-order closed-loop response of time constant lam after the "
          "dead time, computed once per sample interval.", lam=3.0, sample=0.5, **MODEL)
class Dahlin(ModelBased):
    def setup(self): self.clock, self.u, self.e = 0.0, deque(maxlen=4000), None

    def algorithm(self, c, error):
        p, T = self.p, max(self.p["sample"], self.dt)
        self.clock += self.dt
        if self.clock < T - 1e-9:
            return None
        self.clock = 0.0
        K, n = p["Km"] or 1e-6, min(3990, int(round(p["theta"] / T)))
        q, a = math.exp(-T / max(1e-6, p["lam"])), math.exp(-T / max(1e-6, p["tau"]))
        self.u.append(c.out)                     # output really applied over the last sample
        old = self.u[-1 - n] if len(self.u) > n else self.u[0]
        e1, self.e = (error if self.e is None else self.e), error
        return q * c.out + (1 - q) * old + (1 - q) / (K * (1 - a)) * (error - a * e1)


@strategy("mpc", "Model predictive control", ["CV1 / MV1", "CV2 / MV2"],
          "Predicts up to four PVs from identified step responses and optimises future moves of both valves "
          "within their limits, with measured loads as feedforward. Loop 1 AUTO/MAN switches the controller.",
          cvs=1, mvs=1, sample=0.5, horizon=60, moves=6, suppression1=0.25, ref_tau=3.0, weight1=1.0, weight2=1.0,
          weight3=1.0, weight4=1.0, max_move=20.0, load_ff=True, sp3=50.0, sp4=50.0)
class MPCStrategy(Strategy):
    uses_mv2, is_mpc, no_pid = True, True, True

    def setup(self): self.mpc = self.S = None; self.clock = 0.0; self.stale = True; self.cycle = {}

    def param_changed(self, k):
        if k in ("sample", "horizon", "cvs"):
            self.S = None                # must be identified again
        if k not in ("sp3", "sp4", "load_ff"):
            self.stale = True

    def set_param(self, k, v):
        lim = {"cvs": (1, 4), "mvs": (1, 2), "horizon": (5, 200), "moves": (1, 20)}.get(k)
        if lim and not lim[0] <= number(v, k) <= lim[1]:
            raise ValueError(f"{k} must be {lim[0]} to {lim[1]}")
        if k in ("sample", "suppression1") and number(v, k) <= 0:
            raise ValueError(f"{k} must be above zero")
        super().set_param(k, v)

    def set_mode(self, i, mode):
        if mode == "AUTO" and self.S is None:
            raise ValueError("identify the step responses first (MPC tab)")
        for c in self.loops:
            c.set_mode(mode)
        self.stale = True

    def step(self, ctx):
        a, b = self.loops
        p, pv = self.p, ctx["pv"]
        b.pv_index = 1 if len(pv) > 1 else 0
        a.begin(pv[0], self.dt)
        b.begin(pv[b.pv_index], self.dt)
        n = min(p["cvs"], len(pv))
        self.clock += self.dt
        if a.mode == "MAN" or self.S is None:
            self.stale = True
            if a.mode != "MAN":
                a.mode = b.mode = "MAN"
        elif self.stale or self.clock >= p["sample"] - 1e-9:
            self.clock = 0.0
            filt = ([a.pv, b.pv] + pv[2:])[:n] if len(pv) > 1 else [a.pv]
            u = [a.out, b.out]
            if self.stale:
                self.mpc = MPC(self.S[:n], p["horizon"], p["moves"], p["suppression1"], p["ref_tau"], p["sample"],
                               [p[f"weight{i+1}"] for i in range(n)], p["max_move"])
                self.mpc.start(filt)
                self.last_load, self.stale = list(ctx["load"]), False
            else:
                dl = [x - y if p["load_ff"] else 0.0 for x, y in zip(ctx["load"], self.last_load)]
                self.last_load = list(ctx["load"])
                self.mpc.advance(filt, dl)
            sp = [a.sp_work, b.sp_work, p["sp3"], p["sp4"]][:n]
            free = self.mpc.Y.copy()
            du = self.mpc.solve(sp, u, [a.c["out_low"], b.c["out_low"]], [a.c["out_high"], b.c["out_high"]],
                                (True, p["mvs"] > 1))
            self.mpc.apply(du)
            a.out, b.out = float(u[0] + du[0]), float(u[1] + du[1])
            self.cycle = {"free": free, "planned": self.mpc.Y.copy(), "moves": [float(x) for x in du]}
        return a.signal, b.signal


def catalogue():
    return [{"key": s.key, "title": s.title, "doc": s.doc, "needs_pv": s.needs_pv, "params": s.defaults,
             "choices": {k: list(v) for k, v in s.choices.items()}} for s in STRATEGIES.values()]
