"""PID controller with the options found in commercial control systems.

Everything is in percent of span and minutes.  The integral term uses
back-calculation: after each scan the strategy tells the controller, through
``feedback``, which output was really used (limited, selected, tracked...).
"""
from __future__ import annotations

import math

MODES = ("MAN", "AUTO", "CAS")
CONFIG = dict(
    K=1.0, Ti=10.0, Td=0.0, action="reverse", form="ideal", beta=1.0, gamma=0.0, deriv_filter=8.0,
    antiwindup="back-calculation", pv_filter=0.0, scan=0.0, out_low=0.0, out_high=100.0, out_rate=0.0,
    sp_low=0.0, sp_high=100.0, sp_rate=0.0, pv_tracking=True, error="linear", gap=2.0, gap_gain=0.2,
    reverse_out=False, schedule=False, schedule_by="PV", zones=[[25, 1, 1, 1], [50, 1, 1, 1], [75, 1, 1, 1], [100, 1, 1, 1]],
    hh=100.0, h=95.0, l=5.0, ll=0.0, dev=100.0)
CHOICES = dict(action=("reverse", "direct"), form=("ideal", "series", "parallel"),
               antiwindup=("back-calculation", "clamp", "none"), error=("linear", "gap", "squared"),
               schedule_by=("PV", "SP", "OUT"))
NONNEG = {"K", "Ti", "Td", "pv_filter", "scan", "out_rate", "sp_rate", "gap", "gap_gain", "dev"}


def number(x, name="value"):
    try:
        x = float(x)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number") from None
    if not math.isfinite(x):
        raise ValueError(f"{name} must be finite")
    return x


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


class PID:
    def __init__(self, name="Controller", pv_index=0, **cfg):
        self.name, self.pv_index = name, pv_index
        self.c = {k: ([list(z) for z in v] if k == "zones" else v) for k, v in CONFIG.items()}
        self.mode, self.has_cas = "MAN", False
        self.sp = self.sp_work = 50.0      # target and ramped set point
        self.pv = self.out = 0.0
        self.I = self.other = self.sKe = 0.0
        self.t, self.pvf, self.dx, self.rebalance = 0.0, None, None, True
        self.sp_last = None                # set point at the previous scan
        self.ff, self.ffmul, self.fired = 0.0, 1.0, False
        self.configure(cfg)

    def configure(self, cfg):
        new = dict(self.c)
        for k, v in cfg.items():
            if k not in CONFIG:
                raise ValueError(f"unknown controller option '{k}'")
            if k == "zones":
                try:
                    v = sorted([number(x, "zone value") for x in z] for z in v)
                except TypeError:
                    raise ValueError("zones must be a list of [upper limit, K, Ti, Td multipliers]") from None
                if not 1 <= len(v) <= 5 or any(len(z) != 4 or min(z[1:]) <= 0 for z in v):
                    raise ValueError("use 1-5 zones: upper limit and positive multipliers for K, Ti, Td")
            elif isinstance(CONFIG[k], bool):
                v = bool(v)
            elif k in CHOICES:
                if v not in CHOICES[k]:
                    raise ValueError(f"{k} must be one of {', '.join(CHOICES[k])}")
            else:
                v = number(v, k)
                if k in NONNEG and v < 0:
                    raise ValueError(f"{k} cannot be negative")
            new[k] = v
        if new["deriv_filter"] < 1:
            raise ValueError("deriv_filter must be at least 1")
        if new["out_low"] >= new["out_high"] or new["sp_low"] >= new["sp_high"]:
            raise ValueError("a low limit must be below its high limit")
        self.c = new
        # With integral action, re-trim I so that new settings do not bump the valve.
        if new["Ti"] > 0:
            self.rebalance = True

    # ------------------------------------------------------------- operator
    def set_mode(self, mode):
        if mode not in MODES or (mode == "CAS" and not self.has_cas):
            raise ValueError(f"mode {mode} is not available on {self.name}")
        if self.mode == "MAN" and mode != "MAN":
            self.rebalance, self.sp_last = True, self.sp_work
        self.mode = mode

    def set_out(self, x):
        if self.mode != "MAN":
            raise ValueError("put the controller in MAN to enter an output")
        self.out = clamp(number(x), self.c["out_low"], self.c["out_high"])

    def set_sp(self, x):
        if self.mode == "CAS":
            raise ValueError("the set point is remote in CAS mode")
        self.sp = clamp(number(x), self.c["sp_low"], self.c["sp_high"])

    def set_bias(self, x):
        """Manual reset for P-only control."""
        if self.c["Ti"] > 0:
            raise ValueError("manual reset applies only when integral action is off (Ti = 0)")
        self.I, self.rebalance = number(x), False

    @property
    def signal(self):
        """What goes to the field: the output, or its complement."""
        return 100.0 - self.out if self.c["reverse_out"] else self.out

    # ----------------------------------------------------------------- scan
    def tuning(self):
        """Present ideal-form (K, Ti, Td) after scheduling and form conversion."""
        c = self.c
        K, Ti, Td = c["K"], c["Ti"], c["Td"]
        if c["schedule"]:
            x = {"PV": self.pv, "SP": self.sp_work, "OUT": self.out}[c["schedule_by"]]
            z = next((z for z in c["zones"] if x <= z[0]), c["zones"][-1])
            K, Ti, Td = K * z[1], Ti * z[2], Td * z[3]
        if c["form"] == "series" and Ti > 0:
            K, Ti, Td = K * (1 + Td / Ti), Ti + Td, Ti * Td / (Ti + Td)
        elif c["form"] == "parallel" and K > 0:   # Ti and Td act independently of K
            Ti, Td = Ti * K, Td / K
        return K, Ti, Td

    def begin(self, pv, dt):
        """Filter the PV and move the set point. True when a scan is due."""
        c = self.c
        if self.pvf is None:
            self.pvf = pv
        self.pvf += (1 - math.exp(-dt / c["pv_filter"]) if c["pv_filter"] > 0 else 1.0) * (pv - self.pvf)
        self.pv = self.pvf
        if self.mode == "MAN" and c["pv_tracking"]:
            self.sp = self.sp_work = clamp(self.pv, c["sp_low"], c["sp_high"])
        r = c["sp_rate"] * dt
        self.sp_work = self.sp if r <= 0 else self.sp_work + clamp(self.sp - self.sp_work, -r, r)
        self.t += dt
        self.fired = self.t >= c["scan"] - 1e-9
        if self.fired:
            self.h, self.t = self.t, 0.0
        return self.fired

    def limit(self, u):
        c = self.c
        u = clamp(u, c["out_low"], c["out_high"])
        if c["out_rate"] > 0:
            m = c["out_rate"] * self.h
            u = clamp(u, self.out - m, self.out + m)
        return u

    def compute(self, pv, dt, ff=0.0, ffmul=1.0, track=None):
        """One controller scan. ``track`` forces the output (bumplessly)."""
        if track is not None:
            self.out = track
        if not self.begin(pv, dt):
            return self.out
        c, h, pv = self.c, self.h, self.pv
        s = 1.0 if c["action"] == "reverse" else -1.0
        K, Ti, Td = tun = self.tuning()
        if tun != getattr(self, "last_tuning", tun) and Ti > 0:
            self.rebalance = True
        self.last_tuning = tun
        def proportional(sp):
            """(P term, shaped error) for a set point."""
            e = sp - pv
            if c["error"] == "linear":
                return s * K * (c["beta"] * sp - pv), e
            if c["error"] == "squared":
                e = e * abs(e) / 100
            else:
                g = clamp(e, -c["gap"], c["gap"])
                e = c["gap_gain"] * g + (e - g)
            return s * K * e, e
        P, En = proportional(self.sp_work)
        # filtered derivative
        x = c["gamma"] * self.sp_work - pv
        if self.dx is None:
            self.dx = x
        D = 0.0
        if Td > 0:
            tf = max(Td / c["deriv_filter"], h)
            D = s * K * Td * (x - self.dx) / tf
            self.dx += (1 - math.exp(-h / tf)) * (x - self.dx)
        else:
            self.dx = x
        self.ff, self.ffmul, self.other = ff, ffmul, P + D
        self.sKe, self.Ti = s * K * En, Ti
        if self.mode == "MAN" or track is not None:
            self.I = (self.out - ff) / ffmul - self.other
        elif self.rebalance:     # trim against the old set point, so a new one still acts
            old = self.sp_work if self.sp_last is None else self.sp_last
            self.I = (self.out - ff) / ffmul - proportional(old)[0] - D
        self.rebalance, self.sp_last = False, self.sp_work
        if self.mode != "MAN" and track is None:
            self.raw = ffmul * (self.other + self.I) + ff
            self.out = self.limit(self.raw)
        else:
            self.raw = self.out
        self.feedback_pending = track is None and self.mode != "MAN"
        return self.out

    def feedback(self, used):
        """Finish the scan: integrate, given the output actually used."""
        if not self.fired or not getattr(self, "feedback_pending", False):
            return
        self.feedback_pending = False
        if self.Ti <= 0:
            return
        k, gap, how = min(1.0, self.h / self.Ti), (used - self.raw) / self.ffmul, self.c["antiwindup"]
        if how == "back-calculation":
            self.I += k * (self.sKe + gap)
        elif how == "none" or abs(gap) < 1e-9 or gap * self.sKe > 0:
            self.I += self.h / self.Ti * self.sKe

    def alarms(self):
        c, a = self.c, []
        if self.pv >= c["hh"]: a.append("HH")
        elif self.pv >= c["h"]: a.append("H")
        if self.pv <= c["ll"]: a.append("LL")
        elif self.pv <= c["l"]: a.append("L")
        if self.mode != "MAN" and abs(self.sp_work - self.pv) >= c["dev"]: a.append("DEV")
        return a
