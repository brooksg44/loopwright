"""Model fitting, tuning rules, frequency response and an optimiser."""
from __future__ import annotations

import math

import numpy as np


def nelder_mead(f, x0, step=0.4, iters=150, tol=1e-6):
    n = len(x0)
    pts = [np.array(x0, float)] + [np.array(x0, float) + step * np.eye(n)[i] for i in range(n)]
    s = sorted(((f(p), i, p) for i, p in enumerate(pts)), key=lambda t: t[:2])
    k = n + 1
    for _ in range(iters):
        if abs(s[-1][0] - s[0][0]) <= tol * (abs(s[0][0]) + 1e-12):
            break
        c, w = np.mean([p for _, _, p in s[:-1]], axis=0), s[-1][2]
        r = c + (c - w)
        fr = f(r)
        if fr < s[0][0]:
            e = c + 2 * (c - w)
            fe = f(e)
            new = (fe, k, e) if fe < fr else (fr, k, r)
        elif fr < s[-2][0]:
            new = (fr, k, r)
        else:
            q = c + 0.5 * ((r if fr < s[-1][0] else w) - c)
            fq = f(q)
            if fq < min(fr, s[-1][0]):
                new = (fq, k, q)
            else:
                b = s[0][2]
                s = [s[0]] + [(f(b + 0.5 * (p - b)), k + i, b + 0.5 * (p - b)) for i, (_, _, p) in enumerate(s[1:])]
                k += n
                s.sort(key=lambda t: t[:2])
                continue
        k += 1
        s = sorted(s[:-1] + [new], key=lambda t: t[:2])
    return s[0][2], s[0][0]


# ---------------------------------------------------------- identification
def _delayed(u, n):
    k = int(n)
    i = np.arange(len(u))
    a, b = u[np.maximum(0, i - k)], u[np.maximum(0, i - k - 1)]
    return a + (n - k) * (b - a)


def _lag(u, a):
    y, x = np.empty(len(u)), u[0]
    for i, v in enumerate(u.tolist()):
        y[i] = x
        x += a * (v - x)
    return y


def fit(t, u, y, kind="fopdt"):
    """Fit a model to any record of output u and PV y (not only steps).

    kind: fopdt, sopdt or integrating. Returns gain K, tau, (tau2), theta and R2.
    """
    t, u, y = (np.asarray(a, float) for a in (t, u, y))
    if len(t) < 20:
        raise ValueError("there is not enough history to fit; let the simulation run first")
    if np.ptp(u) < 0.2:
        raise ValueError("the output did not move in this window; make a step test first")
    m = max(1, len(t) // 600)
    t, u, y = t[::m], u[::m], y[::m]
    dt, span = float(np.mean(np.diff(t))), float(t[-1] - t[0])

    def linear(x):
        cols = [x, np.ones_like(x)] + ([t - t[0]] if kind == "integrating" else [])
        A = np.stack(cols, 1)
        co, *_ = np.linalg.lstsq(A, y, rcond=None)
        r = y - A @ co
        return co, float(r @ r), A @ co

    def parts(z):
        theta = abs(z[-1])
        du = _delayed(u, theta / dt)
        if kind == "integrating":
            return np.concatenate([[0.0], np.cumsum(du[:-1] - u[0]) * dt])
        for q in z[:-1]:
            du = _lag(du, 1 - math.exp(-dt / max(dt / 5, math.exp(min(20, q)))))
        return du

    def cost(z):
        if abs(z[-1]) > span / 2 or any(q > math.log(span * 5) for q in z[:-1]):
            return 1e18
        return linear(parts(z))[1]

    best = None
    for f1 in (0.02, 0.08, 0.25):
        for f2 in (0.005, 0.05, 0.15):
            z0 = {"integrating": [f2 * span], "fopdt": [math.log(f1 * span), f2 * span],
                  "sopdt": [math.log(f1 * span), math.log(f1 * span / 4), f2 * span]}[kind]
            z = nelder_mead(cost, z0, step=0.03 * span if kind == "integrating" else 0.3, iters=60)
            if best is None or z[1] < best[1]:
                best = z
    z, _ = nelder_mead(cost, best[0], step=0.1, iters=200, tol=1e-9)
    co, sse, yhat = linear(parts(z))
    out = {"kind": kind, "K": float(co[0]), "theta": float(abs(z[-1])),
           "r2": 1 - sse / max(1e-12, float(((y - y.mean()) ** 2).sum()))}
    if kind != "integrating":
        taus = sorted((max(dt / 5, math.exp(q)) for q in z[:-1]), reverse=True)
        out["tau"] = float(taus[0])
        if kind == "sopdt":
            out["tau2"] = float(taus[1])
    out["t"], out["y"] = t.tolist(), yhat.tolist()
    return out


# ------------------------------------------------------------ tuning rules
def rules(m, lam=None):
    """Tuning suggestions (ideal form) for a fitted model."""
    K, L = abs(m["K"]), max(m["theta"], 1e-3)
    if K < 1e-6:
        raise ValueError("the fitted gain is practically zero")
    out = []
    add = lambda n, k, ti, td=0.0: out.append({"rule": n, "K": k, "Ti": ti, "Td": td})
    if m["kind"] == "integrating":
        lam = lam or 3 * L
        add("Lambda PI", (2 * lam + L) / (K * (lam + L) ** 2), 2 * lam + L)
        add("SIMC PI", 1 / (K * 2 * L), 8 * L)
        add("Ziegler-Nichols PI", 0.9 / (K * L), 3.33 * L)
        add("Ziegler-Nichols PID", 1.2 / (K * L), 2 * L, 0.5 * L)
        return out
    T, T2 = m["tau"], m.get("tau2", 0.0)
    if T2:  # half rule reduces second order to first
        full, L0, T0 = (T, T2, L), L, T
        T, L = T + T2 / 2, L + T2 / 2
    r = L / T
    lam = lam or max(T, 3 * L) if lam is None else lam
    add("Lambda PI", T / (K * (lam + L)), T)
    add("IMC PID", (T + L / 2) / (K * (max(lam / 3, 0.8 * L) + L / 2)), T + L / 2, T * L / (2 * T + L))
    add("SIMC PI", T / (K * 2 * L), min(T, 8 * L))
    if T2:
        a, b, l0 = full
        ti = min(a, 8 * l0)
        kc = a / (K * 2 * l0)                    # series form, converted to ideal
        add("SIMC PID", kc * (1 + b / ti), ti + b, ti * b / (ti + b))
    add("AMIGO PI", (0.15 + (0.35 - L * T / (L + T) ** 2) * T / L) / K, 0.35 * L + 13 * L * T * T / (T * T + 12 * L * T + 7 * L * L))
    add("Ziegler-Nichols P", 1 / (K * r), 0.0)
    add("Ziegler-Nichols PI", 0.9 / (K * r), 3.33 * L)
    add("Ziegler-Nichols PID", 1.2 / (K * r), 2 * L, 0.5 * L)
    add("Cohen-Coon PI", (0.9 / r + 0.083) / K, L * (3.33 + 0.31 * r) / (1 + 2.22 * r))
    add("Cohen-Coon PID", (1.35 / r + 0.25) / K, L * (2.5 + 0.46 * r) / (1 + 0.61 * r), 0.37 * L / (1 + 0.19 * r))
    return out


def rules_ultimate(Ku, Pu):
    return [dict(rule=n, K=a * Ku, Ti=b * Pu, Td=c * Pu) for n, a, b, c in (
        ("Tyreus-Luyben PI", 1 / 3.2, 2.2, 0), ("Tyreus-Luyben PID", 1 / 2.2, 2.2, 1 / 6.3),
        ("Ziegler-Nichols P", 0.5, 0, 0), ("Ziegler-Nichols PI", 0.45, 1 / 1.2, 0),
        ("Ziegler-Nichols PID", 0.6, 0.5, 0.125), ("Some-overshoot PID", 0.33, 0.5, 1 / 3),
        ("No-overshoot PID", 0.2, 0.5, 1 / 3))]


# ------------------------------------------------------ frequency response
def frequency(m, K, Ti, Td, N=8.0):
    """Open-loop response and stability margins of model m with an ideal PID."""
    scale = max(m["theta"], 0.05 * m.get("tau", m["theta"] * 5), 1e-3)
    w = np.logspace(-3.5, 1.7, 1500) / scale
    s = 1j * w
    G = abs(m["K"]) * np.exp(-s * m["theta"])
    G = G / s if m["kind"] == "integrating" else G / (m["tau"] * s + 1) / (m.get("tau2", 0) * s + 1)
    C = K * (1 + (1 / (Ti * s) if Ti > 0 else 0) + Td * s / (Td / N * s + 1))
    Lw = G * C
    mag, ph = np.abs(Lw), np.unwrap(np.angle(Lw))
    ph -= 2 * math.pi * round((ph[0] + math.pi / 2) / (2 * math.pi))
    def cross(x):  # first downward crossing of zero, interpolated in log w
        i = np.nonzero((x[:-1] > 0) & (x[1:] <= 0))[0]
        if not len(i):
            return None
        i = i[0]
        f = x[i] / (x[i] - x[i + 1])
        return i, f
    interp = lambda a, c: float(a[c[0]] + c[1] * (a[c[0] + 1] - a[c[0]]))
    lg = np.log(mag)
    pc, gc = cross(ph + math.pi), cross(lg)
    gm = math.exp(-interp(lg, pc)) if pc else None
    pm = math.degrees(interp(ph, gc)) + 180 if gc else None
    stable = (gm is None or gm > 1) and (pm is None or pm > 0)
    k = slice(None, None, 6)
    return {"w": w[k].tolist(), "mag": (20 * np.log10(mag[k])).tolist(), "phase": np.degrees(ph[k]).tolist(),
            "re": Lw.real[k].tolist(), "im": Lw.imag[k].tolist(), "gm": gm, "pm": pm,
            "ms": float(np.max(1 / np.abs(1 + Lw))) if stable else None, "stable": stable,
            "Pu": 2 * math.pi / float(np.exp(interp(np.log(w), pc))) if pc else None}
