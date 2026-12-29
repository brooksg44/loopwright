"""A running simulation: process + strategy + disturbances + history."""
from __future__ import annotations

import copy
import math
import random
import threading

import numpy as np

from . import library, tuning
from .pid import CONFIG, PID, clamp, number
from .process import N_LOAD, N_PV, Process
from .strategies import STRATEGIES

FORMAT = "loopwright-1"
COLUMNS = ["t", "pv1", "pv2", "pv3", "pv4", "sp1", "sp2", "out1", "out2", "mv1", "mv2", "load1", "load2"]
POINTS = 1200           # samples per trend width
KEEP = 24000            # samples kept in memory
AUTO = dict(walk=False, walk_size=1.0, step=False, step_size=10.0, step_every=20.0, sine=False, sine_size=5.0,
            sine_period=15.0, ramp=False, ramp_rate=1.0, low=10.0, high=90.0)


class Load:
    """A disturbance: manual value plus automatic variations."""
    def __init__(self, value, rng):
        self.base, self.rng, self.auto, self.on = value, rng, dict(AUTO), False
        self.value, self.t, self.next, self.jump, self.walk = value, 0.0, 0.0, 0.0, 0.0

    def step(self, dt):
        if self.on:
            a = self.auto
            self.t += dt
            if a["walk"]:   # mean-reverting random walk, 5 min memory
                self.walk += -self.walk * dt / 5 + a["walk_size"] * math.sqrt(dt) * self.rng.gauss(0, 1)
            if a["step"] and self.t >= self.next:
                self.jump = self.rng.uniform(-1, 1) * a["step_size"]
                self.next = self.t + self.rng.expovariate(1 / max(0.01, a["step_every"]))
            if a["ramp"]:
                self.base = clamp(self.base + a["ramp_rate"] * dt, a["low"], a["high"])
            sine = a["sine_size"] * math.sin(2 * math.pi * self.t / max(0.01, a["sine_period"])) if a["sine"] else 0.0
            x = self.base + (self.walk if a["walk"] else 0) + (self.jump if a["step"] else 0) + sine
            self.value = clamp(x, a["low"], a["high"])
        else:
            self.value = self.base
        return self.value


class Metrics:
    """Control-quality scores for one loop since the last reset."""
    def __init__(self, loop): self.reset(loop)

    def reset(self, loop):
        self.t = self.iae = self.ise = self.itae = self.travel = self.peak = self.over = 0.0
        self.sp0, self.pv0, self.last, self.reversals, self.dir = loop.sp, loop.pv, loop.out, 0, 0

    def step(self, loop, dt):
        e = loop.sp_work - loop.pv
        self.t += dt
        self.iae += abs(e) * dt
        self.ise += e * e * dt
        self.itae += self.t * abs(e) * dt
        self.peak = max(self.peak, abs(e))
        d = loop.out - self.last
        self.travel += abs(d)
        if abs(d) > 0.05:
            s = 1 if d > 0 else -1
            self.reversals += self.dir * s < 0
            self.dir = s
        self.last = loop.out
        size = loop.sp - self.pv0
        if abs(size) > 0.5:
            self.over = max(self.over, 100 * (loop.pv - loop.sp) / size)

    def dict(self):
        return dict(minutes=self.t, iae=self.iae, ise=self.ise, itae=self.itae, peak=self.peak, overshoot=self.over,
                    travel=self.travel, reversals=int(self.reversals))


class Relay:
    """Relay (limit-cycle) test on one loop; reports ultimate gain and period."""
    def __init__(self, loop, size, t, noise):
        self.loop, self.size, self.t0, self.mode = loop, size, t, loop.mode
        self.sp, self.centre = loop.pv, loop.out
        if self.centre - size < loop.c["out_low"] or self.centre + size > loop.c["out_high"]:
            raise ValueError("no room for the relay step; choose a smaller size or another operating point")
        self.track = loop.c["pv_tracking"]
        loop.c["pv_tracking"] = False
        loop.set_mode("MAN")
        loop.sp = self.sp
        self.hyst = max(0.05, 3 * noise)   # wide enough to ignore noise
        self.state, self.cross, self.hi, self.lo, self.amps = 1, [], -1e9, 1e9, []

    def step(self, t, limit):
        """Returns None while running, then a result or an error message."""
        c = self.loop
        s = 1 if c.c["action"] == "reverse" else -1
        e = self.sp - c.pv
        self.hi, self.lo = max(self.hi, c.pv), min(self.lo, c.pv)
        if e > self.hyst and self.state < 0 or e < -self.hyst and self.state > 0:
            self.state = -self.state
            if self.state > 0:
                self.cross.append(t)
                self.amps.append((self.hi - self.lo) / 2)
                self.hi, self.lo = -1e9, 1e9
        c.out = self.centre + s * self.state * self.size
        if len(self.cross) >= 5:
            Pu = (self.cross[-1] - self.cross[-3]) / 2
            a = sum(self.amps[-2:]) / 2
            Ku = 4 * self.size / (math.pi * math.sqrt(max(1e-6, a * a - self.hyst ** 2)))
            return dict(Ku=Ku, Pu=Pu, amplitude=a, rules=tuning.rules_ultimate(Ku, Pu))
        if t - self.t0 > limit:
            return "The loop did not cycle in time. Check the controller action, or use a bigger step."
        return None

    def stop(self):
        c = self.loop
        c.out = self.centre
        c.c["pv_tracking"] = self.track
        c.sp = c.sp_work = self.sp
        if self.mode != "MAN":
            c.set_mode("AUTO")


class Session:
    """Thread-safe facade used by the web interface, the CLI and scripts."""

    def __init__(self, model="practice", strategy=None, seed=1):
        self.lock = threading.RLock()
        self.running, self.speed, self.seed, self.rev, self.events = False, 30.0, seed, 0, []
        self.load_model(model, strategy)

    # -------------------------------------------------------------- set-up
    def load_model(self, model, strategy=None):
        """``model`` is a library key or a model description (dict)."""
        with self.lock:
            if isinstance(model, str):
                if model not in library.MODELS:
                    raise ValueError(f"there is no model '{model}'")
                spec, key = library.MODELS[model], model
            else:
                spec, key = model, None
            proc = Process(spec, self.seed)
            setups = proc.spec.get("setups") or {}
            strategy = strategy or next(iter(setups), "feedback")
            self._check(strategy, proc)
            self.proc, self.key = proc, key
            self.rng = random.Random(self.seed + 1)
            self.loads = [Load(x, random.Random(self.rng.random())) for x in proc.load]
            self.t, self.hist, self.base_index, self.relay, self.result = 0.0, [], 0, None, None
            self.trend_epoch = getattr(self, "trend_epoch", 0) + 1
            self.rec = max(proc.dt, proc.trend / POINTS)
            self.rec_next = 0.0
            self.set_strategy(strategy)

    def _check(self, key, proc):
        if key not in STRATEGIES:
            raise ValueError(f"there is no strategy '{key}'")
        s = STRATEGIES[key]
        if len(proc.pvs) < s.needs_pv:
            raise ValueError(f"'{s.title}' needs {s.needs_pv} PVs, but this process has {len(proc.pvs)}")

    def set_strategy(self, key):
        """Change strategy on the running process, valves staying put."""
        with self.lock:
            self._check(key, self.proc)
            self._stop_relay()
            st = STRATEGIES[key](self.proc.dt)
            preset = (self.proc.spec.get("setups") or {}).get(key, [])
            for c, cfg in zip(st.loops, preset):
                c.configure({k: v for k, v in cfg.items() if k in CONFIG})
            for k, v in ((self.proc.spec.get("params") or {}).get(key) or {}).items():
                st.set_param(k, v)
            pv = self.proc.read(False)
            st.begin_at(list(self.proc.mv), pv)
            for c, cfg in zip(st.loops, preset):
                c.sp = c.sp_work = cfg.get("sp", c.sp)
            for c in st.loops:
                c.pv = c.pvf = pv[c.pv_index] if 0 <= c.pv_index < len(pv) else c.out
            self.strategy, self.pv = st, pv
            self.metrics = [Metrics(c) for c in st.loops]
            if self.proc.spec.get("start_auto") and preset:
                for c in st.loops:
                    c.set_mode("AUTO")
            self._record()
            self._changed(f"Strategy: {st.title}")

    def _changed(self, text=None):
        self.rev += 1
        if text:
            self.events = (self.events + [[round(self.t, 3), text]])[-200:]

    def loop(self, i):
        if not isinstance(i, int) or not 0 <= i < len(self.strategy.loops):
            raise ValueError("there is no such controller")
        return self.strategy.loops[i]

    def _span(self, i):
        """Engineering range (low, high, units) of loop i."""
        k = self.loop(i).pv_index
        if not 0 <= k < len(self.proc.pvs):
            return 0.0, 100.0, "%"
        p = self.proc.pvs[k]
        return p["low"], p["high"], p["units"]

    # ------------------------------------------------------------- running
    def step(self, n=1):
        with self.lock:
            pr, st, dt = self.proc, self.strategy, self.proc.dt
            for _ in range(n):
                pr.load[:] = [x.step(dt) for x in self.loads]
                self.pv = pr.read()
                mv = st.step({"pv": self.pv, "load": pr.load, "proc": pr})
                pr.mv[:] = [clamp(m, 0.0, 100.0) for m in mv]
                if self.relay:
                    r = self.relay.step(self.t, 40 * pr.trend)
                    if r is not None:
                        self.result = r if isinstance(r, dict) else {"error": r}
                        self._stop_relay()
                        self._changed("Relay test finished")
                pr.step()
                self.t += dt
                for m, c in zip(self.metrics, st.loops):
                    m.step(c, dt)
                if self.t >= self.rec_next - 1e-9:
                    self._record()

    def run(self, minutes):
        """Advance by simulated minutes (headless use)."""
        self.step(max(0, round(number(minutes) / self.proc.dt)))
        return self

    def _record(self):
        pr, lo = self.proc, self.strategy.loops
        pv = [pr.eng(i, x) for i, x in enumerate(self.pv)] + [None] * (N_PV - len(self.pv))
        sp, out = [], []
        for i in range(2):
            if i < len(lo):
                a, b, _ = self._span(i)
                sp.append(a + lo[i].sp_work * (b - a) / 100)
                out.append(lo[i].out)
            else:
                sp.append(None)
                out.append(None)
        self.hist.append([round(x, 5) if x is not None else None for x in [self.t, *pv, *sp, *out, *pr.mv, *pr.load]])
        self.rec_next = self.t + self.rec
        if len(self.hist) > KEEP + 2000:
            del self.hist[:2000]
            self.base_index += 2000

    def history(self):
        """Dict of numpy arrays, one per column."""
        with self.lock:
            a = np.array(self.hist, dtype=float)
        return {c: a[:, i] for i, c in enumerate(COLUMNS)}

    def csv(self):
        with self.lock:
            rows = list(self.hist)
        return "\n".join([",".join(COLUMNS)] + [",".join("" if x is None else repr(x) for x in r) for r in rows]) + "\n"

    # ------------------------------------------------------------ operator
    def set_mode(self, loop, mode):
        with self.lock:
            c = self.loop(loop)
            if self.relay and self.relay.loop is c:
                self._stop_relay()
            self.strategy.set_mode(loop, mode)
            self.metrics[loop].reset(c)
            self._changed(f"{c.name}: {mode}")

    def set_sp(self, loop, value):
        """Set point in engineering units."""
        with self.lock:
            a, b, u = self._span(loop)
            c = self.loop(loop)
            c.set_sp(100 * (number(value) - a) / (b - a))
            self.metrics[loop].reset(c)
            self._changed(f"{c.name}: SP {value:g} {u}")

    def set_out(self, loop, value):
        with self.lock:
            self.loop(loop).set_out(value)
            self._changed(f"{self.loop(loop).name}: OUT {self.loop(loop).out:.4g} %")

    def set_mv2(self, value):
        with self.lock:
            if self.strategy.uses_mv2:
                raise ValueError("this strategy drives MV2 itself")
            self.strategy.mv2_manual = clamp(number(value), 0, 100)
            self._changed(f"MV2: {self.strategy.mv2_manual:g} %")

    def tune(self, loop, **cfg):
        with self.lock:
            c = self.loop(loop)
            c.configure(cfg)
            self._changed(f"{c.name}: " + ", ".join(f"{k}={v:.4g}" if isinstance(v, float) else f"{k}={v}"
                                                    for k, v in cfg.items() if k != "zones"))

    def set_bias(self, loop, value):
        with self.lock:
            self.loop(loop).set_bias(value)
            self._changed()

    def set_param(self, name, value):
        with self.lock:
            self.strategy.set_param(name, value)
            self._changed(f"{name} = {value}")

    def set_load(self, i, value=None, on=None, **auto):
        with self.lock:
            if i not in range(N_LOAD):
                raise ValueError("there is no such load")
            x = self.loads[i]
            new = dict(x.auto)
            for k, v in auto.items():
                if k not in AUTO:
                    raise ValueError(f"unknown load setting '{k}'")
                new[k] = bool(v) if isinstance(AUTO[k], bool) else number(v, k)
            if new["low"] >= new["high"]:
                raise ValueError("the low limit must be below the high limit")
            x.auto = new
            if value is not None:
                x.base = clamp(number(value), 0, 100)
                for m, c in zip(self.metrics, self.strategy.loops):
                    m.reset(c)
            if on is not None:
                x.on = bool(on)
            self._changed(f"LOAD{i+1}: {x.base:g} %" + (" + auto" if x.on else ""))

    def set_di(self, i, on):
        with self.lock:
            if i not in range(len(self.proc.di)):
                raise ValueError("there is no such switch")
            self.proc.di[i] = 1.0 if on else 0.0
            self._changed(f"DI{i+1}: {'on' if on else 'off'}")

    def set_block(self, block, param, value):
        with self.lock:
            self.proc.set_param(block, param, value)
            self._changed(f"{block}.{param} = {value}")

    def set_noise(self, pv, value):
        with self.lock:
            if pv not in range(len(self.proc.pvs)):
                raise ValueError("there is no such PV")
            x = max(0.0, number(value))
            self.proc.pvs[pv]["noise"] = self.proc.spec["pvs"][pv]["noise"] = x
            self._changed(f"PV{pv+1} noise {x:g} %")

    def reset_metrics(self):
        with self.lock:
            for m, c in zip(self.metrics, self.strategy.loops):
                m.reset(c)

    # -------------------------------------------------------------- tuning
    def start_relay(self, loop=0, size=5.0):
        with self.lock:
            c = self.loop(loop)
            if getattr(self.strategy, "no_pid", False):
                raise ValueError("this strategy has no PID to tune")
            if self.strategy.key in ("cascade", "cascade-ff"):
                if loop == 0 and self.strategy.loops[1].mode != "CAS":
                    raise ValueError("put the secondary in CAS before testing the primary")
            size = number(size)
            if size <= 0:
                raise ValueError("the relay size must be above zero")
            self._stop_relay()
            k = c.pv_index
            noise = self.proc.pvs[k]["noise"] if 0 <= k < len(self.proc.pvs) else 0.0
            self.result, self.relay = None, Relay(c, size, self.t, noise)
            self._changed(f"{c.name}: relay test started")

    def _stop_relay(self):
        if getattr(self, "relay", None):
            r, self.relay = self.relay, None
            r.stop()

    def stop_relay(self):
        with self.lock:
            self._stop_relay()
            self._changed("Relay test stopped")

    def fit(self, loop=0, minutes=None, kind="fopdt"):
        """Fit a model of PV versus output over the recent history."""
        if kind not in ("fopdt", "sopdt", "integrating"):
            raise ValueError("unknown model kind")
        with self.lock:
            c = self.loop(loop)
            a, b, _ = self._span(loop)
            if not 0 <= c.pv_index < len(self.proc.pvs):
                raise ValueError("this controller has no process of its own to fit")
        h = self.history()
        t = h["t"]
        keep = t >= t[-1] - (number(minutes) if minutes else self.proc.trend)
        # History outputs at time t act from t onward, as fit() assumes.
        m = tuning.fit(t[keep], h[f"out{loop+1}"][keep], 100 * (h[f"pv{c.pv_index+1}"][keep] - a) / (b - a), kind)
        m["y"] = [a + y * (b - a) / 100 for y in m["y"]]
        m["action"] = "reverse" if m["K"] > 0 else "direct"
        m["rules"] = tuning.rules(m)
        return m

    def identify(self, size=5.0):
        """Step every input of a noise-free copy of the process; store the
        responses for MPC. Returns the normalised response array."""
        with self.lock:
            st = self.strategy
            if not st.is_mpc:
                raise ValueError("choose the model predictive control strategy first")
            proc = self._quiet_process()
            ncv, T, n = min(st.p["cvs"], len(proc.pvs)), st.p["sample"], st.p["horizon"]
        k = max(1, round(T / proc.dt))
        size = number(size)
        if size == 0:
            raise ValueError("the test step cannot be zero")

        def run(j):
            p = copy.deepcopy(proc)
            if j is not None:
                tgt, i = (p.mv, j) if j < 2 else (p.load, j - 2)
                tgt[i] += size if tgt[i] + size <= 100 else -size
                d = tgt[i] - (proc.mv if j < 2 else proc.load)[i]
            y = [p.read(False)[:ncv]]
            for _ in range(n):
                for _ in range(k):
                    p.step()
                y.append(p.read(False)[:ncv])
            return np.array(y).T, (d if j is not None else 1.0)
        base, _ = run(None)
        S = np.zeros((ncv, 4, n + 1))
        for j in range(4):
            y, d = run(j)
            S[:, j] = (y - base) / d
        S[:, :, 0] = 0.0
        if np.abs(S[:, 0]).max() < 1e-6:
            raise ValueError("MV1 had no effect on the controlled variables")
        with self.lock:
            st.S, st.stale = S, True
            self._changed("Step responses identified")
        return S

    def _quiet_process(self):
        p = copy.deepcopy(self.proc)
        for q in p.pvs:
            q["noise"] = 0.0
        for b in p.blocks.values():
            if b.type == "noise":
                b.p["amplitude"] = 0.0
        return p

    def frequency(self, model, loop=0):
        """Margins for a fitted model with the present tuning of a loop."""
        try:
            m = {k: (v if k == "kind" else number(v, k)) for k, v in model.items() if k in ("kind", "K", "tau", "tau2", "theta")}
            if m["kind"] not in ("fopdt", "sopdt", "integrating") or m["theta"] < 0 or m.get("tau", 1) <= 0:
                raise KeyError
            m["K"]
            if m["kind"] != "integrating":
                m["tau"]
        except (KeyError, AttributeError):
            raise ValueError("fit a model first") from None
        with self.lock:
            c = self.loop(loop)
            K, Ti, Td = c.tuning()
        return tuning.frequency(m, K, Ti, Td, c.c["deriv_filter"])

    def optimise(self, loop=0, goal="balanced", structure="PI", evaluations=70):
        """Search for tuning on a noise-free copy: a 5 % set point step and,
        half-way, a 5 % load step."""
        weight = {"tight": 0.0, "balanced": 0.15, "smooth": 0.6}
        if goal not in weight or structure not in ("PI", "PID"):
            raise ValueError("unknown optimiser setting")
        with self.lock:
            if getattr(self.strategy, "no_pid", False):
                raise ValueError("this strategy has no PID to tune")
            c = self.loop(loop)
            proc, st = self._quiet_process(), copy.deepcopy(self.strategy)
        half = min(proc.trend / 2, 4000 * proc.dt)
        span = 2 * int(half / proc.dt)
        cas = st.key in ("cascade", "cascade-ff")

        def score(z):
            K, Ti = math.exp(z[0]), math.exp(z[1])
            Td = Ti * 0.5 / (1 + math.exp(-z[2])) if structure == "PID" else 0.0
            p, s = copy.deepcopy(proc), copy.deepcopy(st)
            q = s.loops[loop]
            q.configure(dict(K=K, Ti=Ti, Td=Td))
            for i, x in enumerate(s.loops):
                if x.mode == "MAN" and i == loop:
                    x.set_mode("AUTO")
            if cas and loop == 0:
                s.loops[1].set_mode("CAS")
            if q.mode == "CAS":
                q.set_mode("AUTO")
            q.sp = q.sp_work = q.pv
            q.sp = q.sp + 5 if q.sp <= 90 else q.sp - 5
            iae, travel, last = 0.0, 0.0, q.out
            for i in range(span):
                if i == span // 2:
                    p.load[0] += 5 if p.load[0] <= 90 else -5
                pv = p.read(False)
                mv = s.step({"pv": pv, "load": p.load, "proc": p})
                p.mv[:] = [clamp(m, 0, 100) for m in mv]
                p.step()
                w = 1 + 2 * (i % (span // 2)) / (span // 2)      # late errors cost more
                iae += w * abs(q.sp - q.pv) * p.dt
                travel += abs(q.out - last)
                last = q.out
            return iae * (1 + weight[goal] * travel / 10)
        x0 = [math.log(max(1e-3, c.c["K"])), math.log(max(proc.dt * 5, c.c["Ti"] or proc.trend / 10))]
        if structure == "PID":
            x0.append(-1.0)
        z, best = tuning.nelder_mead(score, x0, step=0.7, iters=int(evaluations * 0.6), tol=2e-3)
        Ti = math.exp(z[1])
        return dict(K=math.exp(z[0]), Ti=Ti, Td=Ti * 0.5 / (1 + math.exp(-z[2])) if structure == "PID" else 0.0,
                    score=best, before=score(x0))

    # ------------------------------------------------------------- files
    def save(self):
        """Everything needed to rebuild this setup, as a JSON-able dict."""
        with self.lock:
            st = self.strategy
            spec = copy.deepcopy(self.proc.spec)
            spec["mv0"], spec["load0"] = list(self.proc.mv), [x.base for x in self.loads]
            return dict(format=FORMAT, model=spec, strategy=st.key, params=dict(st.p),
                        loops=[dict(config=copy.deepcopy(c.c), mode=c.mode, sp=c.sp) for c in st.loops],
                        mv2=st.mv2_manual, loads=[dict(on=x.on, auto=dict(x.auto)) for x in self.loads],
                        responses=st.S.tolist() if st.is_mpc and st.S is not None else None)

    def restore(self, data):
        """Load a saved setup; the present one survives if the file is bad."""
        if not isinstance(data, dict) or data.get("format") != FORMAT:
            raise ValueError("this is not a Loopwright setup file")
        new = Session(data.get("model"), data.get("strategy"), self.seed)
        try:
            st = new.strategy
            for k, v in (data.get("params") or {}).items():
                st.set_param(k, v)
            if data.get("responses") and st.is_mpc:
                S = np.array(data["responses"], float)
                if S.shape != (min(st.p["cvs"], len(new.proc.pvs)), 4, st.p["horizon"] + 1) or not np.isfinite(S).all():
                    raise ValueError("the stored step responses do not fit this setup")
                st.S = S
            for i, (c, d) in enumerate(zip(st.loops, data.get("loops") or [])):
                c.configure(d.get("config") or {})
                c.sp = c.sp_work = number(d.get("sp", c.sp))
            for i, d in enumerate((data.get("loops") or [])[:len(st.loops)]):
                st.set_mode(i, d.get("mode", "MAN"))
            st.mv2_manual = clamp(number(data.get("mv2", 50)), 0, 100)
            for i, d in enumerate((data.get("loads") or [])[:N_LOAD]):
                new.set_load(i, on=d.get("on", False), **(d.get("auto") or {}))
        except (TypeError, AttributeError, KeyError):
            raise ValueError("the setup file is damaged") from None
        with self.lock:
            for k in ("proc", "key", "rng", "loads", "t", "hist", "base_index", "relay", "result", "rec", "rec_next",
                      "strategy", "pv", "metrics"):
                setattr(self, k, getattr(new, k))
            self.trend_epoch += 1
            self._changed("Setup loaded")

    # ------------------------------------------------------------- display
    def state(self):
        """Slow-changing configuration for the interface."""
        with self.lock:
            st = self.strategy
            return dict(rev=self.rev, epoch=self.trend_epoch, key=self.key, model=self.proc.spec, trend=self.proc.trend,
                        dt=self.proc.dt, running=self.running, speed=self.speed,
                        pvs=[{k: p[k] for k in ("name", "units", "low", "high", "noise")} for p in self.proc.pvs],
                        strategy=dict(key=st.key, title=st.title, doc=st.doc, params=st.p, uses_mv2=st.uses_mv2,
                                      mpc=st.is_mpc, no_pid=getattr(st, "no_pid", False),
                                      identified=bool(st.is_mpc and st.S is not None),
                                      choices={k: list(v) for k, v in st.choices.items()}),
                        loops=[dict(name=c.name, config=c.c, has_cas=c.has_cas, span=self._span(i), pv_index=c.pv_index,
                                    title=self.proc.pvs[c.pv_index]["name"] if 0 <= c.pv_index < len(self.proc.pvs) else "Valve position")
                               for i, c in enumerate(st.loops)],
                        loads=[dict(base=x.base, on=x.on, auto=x.auto) for x in self.loads], mv2=st.mv2_manual,
                        di=self.proc.di, events=self.events[-40:], result=self.result, relay=self.relay is not None)

    def live(self, since=0, epoch=None):
        """Fast-changing values plus history rows after index ``since``."""
        with self.lock:
            if epoch != self.trend_epoch:
                since = 0
            i = max(0, since - self.base_index)
            loops = []
            for k, c in enumerate(self.strategy.loops):
                a, b, _ = self._span(k)
                e = lambda x: a + x * (b - a) / 100
                loops.append(dict(mode=c.mode, pv=e(c.pv), sp=e(c.sp), out=c.out, alarms=c.alarms(),
                                  metrics=self.metrics[k].dict()))
            d = dict(rev=self.rev, epoch=self.trend_epoch, t=self.t, running=self.running, loops=loops, rows=self.hist[i:],
                     next=self.base_index + len(self.hist), mv=self.proc.mv, load=self.proc.load,
                     dos=[dict(name=x["name"], on=self.proc.v[x["slot"]] > 0.5) for x in self.proc.dos],
                     active=getattr(self.strategy, "active", None))
            cy = getattr(self.strategy, "cycle", None)
            if cy and self.strategy.loops[0].mode != "MAN":
                conv = lambda Y: [[self.proc.eng(i, float(v)) for v in y] for i, y in enumerate(Y)]
                d["mpc"] = dict(sample=self.strategy.p["sample"], free=conv(cy["free"]), planned=conv(cy["planned"]), moves=cy["moves"])
            return d

    def inspect(self):
        with self.lock:
            return self.proc.values()
