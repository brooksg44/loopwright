"""Multivariable model predictive control (dynamic-matrix form).

Works in percent of span. Arrays are indexed by sample: element i is the value
i samples from now, so step responses start with 0.
"""
from __future__ import annotations

import numpy as np


class MPC:
    def __init__(self, S, horizon=60, moves=6, suppression=0.25, ref_tau=3.0, sample=0.5, weights=None,
                 max_move=100.0):
        """S[cv, input, i]; inputs are MV1, MV2, LOAD1, LOAD2."""
        self.S = np.asarray(S, float)
        self.ncv, _, n1 = self.S.shape
        self.N = n1 - 1
        self.P = int(min(max(2, horizon), self.N))
        self.M = int(min(max(1, moves), self.P))
        self.sample, self.ref_tau, self.max_move = sample, ref_tau, max_move
        w = np.ones(self.ncv) if weights is None else np.asarray(weights, float)
        A = np.zeros((self.ncv * self.P, 2 * self.M))
        for c in range(self.ncv):
            for m in range(2):
                for j in range(self.M):
                    A[c * self.P + j:(c + 1) * self.P, m * self.M + j] = w[c] * self.S[c, m, 1:self.P - j + 1]
        self.w, self.A = w, A
        H = A.T @ A
        scale = np.trace(H) / len(H) or 1.0
        self.H = H + max(1e-6, suppression) * scale * np.eye(len(H))
        # moves -> absolute positions, for the limits
        L = np.kron(np.eye(2), np.tril(np.ones((self.M, self.M))))
        self.Li = np.linalg.inv(L)
        self.Hu = self.Li.T @ self.H @ self.Li
        self.Y = None

    def start(self, pv):
        self.Y = np.tile(np.asarray(pv, float)[:, None], (1, self.N + 1))

    def advance(self, pv, dload):
        """Shift the prediction one sample, correct it, add measured loads."""
        pv = np.asarray(pv, float)
        if self.Y is None:
            self.start(pv)
        Y = self.Y
        tail = Y[:, -1] + (Y[:, -1] - Y[:, -2])   # exact for integrating responses
        Y[:, :-1] = Y[:, 1:]
        Y[:, -1] = tail
        Y += (pv - Y[:, 0])[:, None]
        for k, d in enumerate(dload):
            if d:
                Y += d * self.S[:, 2 + k]

    def solve(self, sp, u, lo, hi, free=(True, True)):
        """Optimal next move for each MV within limits."""
        sp, u = np.asarray(sp, float), np.asarray(u, float)
        i = np.arange(1, self.P + 1)
        decay = np.exp(-i * self.sample / self.ref_tau) if self.ref_tau > 0 else 0 * i
        ref = sp[:, None] - (sp - self.Y[:, 0])[:, None] * decay
        e = (self.w[:, None] * (ref - self.Y[:, 1:self.P + 1])).ravel()
        g = self.A.T @ e
        u0 = np.repeat(u, self.M)
        lo, hi = np.repeat(np.asarray(lo, float), self.M), np.repeat(np.asarray(hi, float), self.M)
        for m in range(2):
            if not free[m]:
                lo[m * self.M:(m + 1) * self.M] = hi[m * self.M:(m + 1) * self.M] = u[m]
        first = np.array([0, self.M])
        lo[first] = np.maximum(lo[first], np.minimum(u - self.max_move, hi[first]))
        hi[first] = np.minimum(hi[first], np.maximum(u + self.max_move, lo[first]))
        x = u0 + np.cumsum(np.linalg.solve(self.H, g).reshape(2, -1), axis=1).ravel()
        if np.any(x < lo) or np.any(x > hi):      # box-constrained QP, coordinate descent
            x = np.clip(x, lo, hi)
            b = self.Li.T @ g + self.Hu @ u0
            d = np.diag(self.Hu)
            for _ in range(200):
                big = 0.0
                for j in range(len(x)):
                    v = min(hi[j], max(lo[j], x[j] + (b[j] - self.Hu[j] @ x) / d[j]))
                    big, x[j] = max(big, abs(v - x[j])), v
                if big < 1e-4:
                    break
        return x[first] - u

    def apply(self, du):
        """Record the moves really made."""
        for m in range(2):
            if du[m]:
                self.Y += du[m] * self.S[:, m]
