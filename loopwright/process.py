"""Compile a JSON model description into a runnable process."""
from __future__ import annotations

import copy
import math
import random

from .blocks import REGISTRY

N_PV, N_MV, N_LOAD, N_DI, N_DO = 4, 2, 2, 2, 4
INPUTS = [f"MV{i+1}" for i in range(N_MV)] + [f"LOAD{i+1}" for i in range(N_LOAD)] + [f"DI{i+1}" for i in range(N_DI)]
MAX_BLOCKS = 500


class ModelError(ValueError):
    """The model description is inconsistent."""


class Process:
    """A network of blocks with up to 4 PVs, 2 MVs and 2 loads.

    ``spec`` keys: name, description, dt, trend, blocks, pvs, dos, mv0, load0,
    settle, tunables.  See docs in the README.
    """

    def __init__(self, spec, seed=1):
        self.spec = spec = copy.deepcopy(spec)
        if not isinstance(spec, dict):
            raise ModelError("a model must be a JSON object")
        self.rng = random.Random(seed)
        try:
            self.dt = float(spec.get("dt", 0.02))
            self.trend = float(spec.get("trend", 60))
            self.mv = [float(x) for x in spec.get("mv0", [50, 50])]
            self.load = [float(x) for x in spec.get("load0", [50, 50])]
        except (TypeError, ValueError):
            raise ModelError("dt, trend, mv0 and load0 must be numbers") from None
        if not 0.0005 <= self.dt <= 5 or not self.dt * 10 <= self.trend <= 1e5:
            raise ModelError("dt must be 0.0005-5 min and trend at least 10 steps")
        if len(self.mv) != N_MV or len(self.load) != N_LOAD:
            raise ModelError("mv0 and load0 each need two values")
        self.di = [0.0] * N_DI
        self._compile()
        self.initialise()

    def _compile(self):
        spec = self.spec
        defs = spec.get("blocks") or []
        if not defs:
            raise ModelError("the model has no blocks")
        if len(defs) > MAX_BLOCKS:
            raise ModelError(f"a model may have at most {MAX_BLOCKS} blocks")
        self.blocks, self.v = {}, [0.0] * len(INPUTS)
        slot = {n: i for i, n in enumerate(INPUTS)}
        for d in defs:
            bid, kind = d.get("id"), d.get("type")
            if not isinstance(bid, str) or not bid or bid in slot:
                raise ModelError(f"block id '{bid}' is missing, reserved or used twice")
            if kind not in REGISTRY:
                raise ModelError(f"block '{bid}': unknown type '{kind}'")
            try:
                b = REGISTRY[kind](bid, d.get("params") or {}, random.Random(self.rng.random()))
            except (ValueError, TypeError) as e:
                raise ModelError(str(e)) from None
            slot[bid] = b.o = len(self.v)
            self.v.append(0.0)
            self.blocks[bid] = b

        def const(x):
            self.v.append(x)
            return len(self.v) - 1

        deps = {}
        for d in defs:
            b, wires, ix = self.blocks[d["id"]], d.get("inputs") or {}, []
            bad = set(wires) - set(b.ports)
            if bad:
                raise ModelError(f"block '{b.id}' has no input '{sorted(bad)[0]}'")
            for port in b.ports:
                src = wires.get(port)
                if src is None or src == "":
                    ix.append(const(b.default_in))
                elif isinstance(src, (int, float)):
                    ix.append(const(float(src)))
                elif src in slot:
                    ix.append(slot[src])
                else:
                    raise ModelError(f"block '{b.id}' input '{port}': there is no '{src}'")
            b.ix = tuple(ix)
            deps[b.id] = {s for s in wires.values() if s in self.blocks} if b.direct else set()

        order, todo = [], dict(deps)
        while todo:
            ready = [i for i, need in todo.items() if not (need & todo.keys())]
            if not ready:
                raise ModelError("algebraic loop (add a lag, dead time or integrator) through: "
                                 + ", ".join(sorted(todo)))
            for i in ready:
                order.append(self.blocks[i])
                del todo[i]
        self.order = order
        self.moving = [b for b in order if type(b).update is not REGISTRY["gain"].update]

        self.pvs = []
        for p in (spec.get("pvs") or [])[:N_PV]:
            if p.get("source") not in slot:
                raise ModelError(f"PV '{p.get('name')}': there is no '{p.get('source')}'")
            q = {"name": str(p.get("name", f"PV{len(self.pvs)+1}")), "units": str(p.get("units", "%")),
                 "low": float(p.get("low", 0)), "high": float(p.get("high", 100)), "source": p["source"],
                 "percent": bool(p.get("percent", False)), "noise": max(0.0, float(p.get("noise", 0)))}
            if q["high"] <= q["low"]:
                raise ModelError(f"PV '{q['name']}': high must be above low")
            q["slot"] = slot[p["source"]]
            self.pvs.append(q)
        if not self.pvs:
            raise ModelError("the model needs at least one PV")
        self.dos = []
        for d in (spec.get("dos") or [])[:N_DO]:
            if d.get("source") not in slot:
                raise ModelError(f"lamp '{d.get('name')}': there is no '{d.get('source')}'")
            self.dos.append({"name": str(d.get("name", "DO")), "slot": slot[d["source"]]})
        for t in spec.get("tunables") or []:
            if t.get("block") not in self.blocks or t.get("param") not in self.blocks[t["block"]].p:
                raise ModelError(f"tunable '{t.get('label')}' does not match a block parameter")

    # ---------------------------------------------------------------- running
    def _inputs(self):
        self.v[:len(INPUTS)] = self.mv + self.load + self.di

    def _outputs(self):
        v = self.v
        for b in self.order:
            y = b.out([v[i] for i in b.ix])
            v[b.o] = y if -1e12 < y < 1e12 else (0.0 if y != y else math.copysign(1e12, y))

    def initialise(self):
        """Start at steady state for the present inputs."""
        self._inputs()
        v = self.v
        for _ in range(300):
            change = 0.0
            for b in self.order:
                y = b.steady([v[i] for i in b.ix])
                if not abs(y) < 1e12:
                    y = 0.0
                change = max(change, abs(y - v[b.o]))
                v[b.o] = y
            if change < 1e-10:
                break
        for _ in range(int(min(2e5, float(self.spec.get("settle", 0)) / self.dt))):
            self.step()
        self._outputs()

    def step(self):
        """Advance one dt using self.mv / self.load / self.di."""
        self._inputs()
        self._outputs()
        v = self.v
        for b in self.moving:
            b.update([v[i] for i in b.ix], self.dt)
        self._outputs()

    def read(self, noisy=True):
        """Present PVs in percent of span."""
        out = []
        for p in self.pvs:
            x = self.v[p["slot"]]
            if not p["percent"]:
                x = 100 * (x - p["low"]) / (p["high"] - p["low"])
            if noisy and p["noise"]:
                x += self.rng.gauss(0, p["noise"])
            out.append(max(-10.0, min(110.0, x)))
        return out

    def eng(self, i, pct):
        p = self.pvs[i]
        return p["low"] + pct * (p["high"] - p["low"]) / 100

    def pct(self, i, eng):
        p = self.pvs[i]
        return 100 * (eng - p["low"]) / (p["high"] - p["low"])

    def set_param(self, block, param, value):
        if block not in self.blocks:
            raise ValueError(f"there is no block '{block}'")
        self.blocks[block].set(param, value)
        for d in self.spec["blocks"]:
            if d["id"] == block:
                d.setdefault("params", {})[param] = self.blocks[block].p[param]

    def values(self):
        d = {n: self.v[i] for i, n in enumerate(INPUTS)}
        d.update({b.id: self.v[b.o] for b in self.order})
        return d
