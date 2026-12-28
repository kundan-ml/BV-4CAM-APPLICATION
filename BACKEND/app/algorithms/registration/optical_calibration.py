"""Empirical lens-like correction adapted from the supplied optical registration code."""

import numpy as np
from scipy.optimize import least_squares

from app.algorithms.registration.grid_calibration import matrix, project


def optical_predict(par, x):
    return distort(project(matrix(par[:8], "homography"), x), par)


def optical_fit(s, d, c, scale, model):
    x = (s - c) / scale
    y = (d - c) / scale
    weights = np.array([1] + [1 / np.sqrt(8)] * 8)[None, :, None]
    n = {"radial1": 9, "radial2": 10, "brown": 12}[model]
    init = np.r_[[1, 0, 0, 0, 1, 0, 0, 0], np.zeros(n - 8)]
    opt = least_squares(
        lambda p: ((optical_predict(p, x) - y) * scale * weights).ravel(),
        init,
        loss="soft_l1",
        f_scale=0.65,
        max_nfev=250,
    )
    return opt.x


def distort(p, par):
    r2 = np.sum(p * p, axis=-1)
    k = par[8]
    k2 = par[9] if len(par) >= 10 else 0.0
    y = p * (1 + k * r2 + k2 * r2 * r2)[..., None]
    if len(par) >= 12:
        a, b = par[10:12]
        u, v = p[..., 0], p[..., 1]
        y += np.stack(
            (
                2 * a * u * v + b * (r2 + 2 * u * u),
                a * (r2 + 2 * v * v) + 2 * b * u * v,
            ),
            -1,
        )
    return y
