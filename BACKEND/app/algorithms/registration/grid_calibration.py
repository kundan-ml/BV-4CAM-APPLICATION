"""Square-grid detection and fitting adapted from the supplied dense registration code."""

import numpy as np
from scipy import ndimage as ndi
from scipy.optimize import least_squares


def detect(a):
    bg = np.percentile(a, 80)
    allc = []
    for th in [0.5, 0.35, 0.65]:
        lab, n = ndi.label(a < bg * th)
        sl = ndi.find_objects(lab)
        counts = np.bincount(lab.ravel())
        for k, s in enumerate(sl, 1):
            if s is None:
                continue
            h = s[0].stop - s[0].start
            w = s[1].stop - s[1].start
            if (
                20 <= h <= 150
                and 20 <= w <= 150
                and counts[k] / (h * w) > 0.55
                and 0.65 < w / h < 1.55
            ):
                c = np.array(
                    [(s[1].start + s[1].stop - 1) / 2, (s[0].start + s[0].stop - 1) / 2]
                )
                if all(np.linalg.norm(c - r[0]) > 15 for r in allc):
                    allc.append((c, w, h))
    return allc


def grid(candidates):
    if not 25 <= len(candidates) <= 2000:
        raise ValueError(
            "Expected a dense square-grid target with at least 25 detectable boxes."
        )
    c = np.array([r[0] for r in candidates])
    sizes = np.array([max(r[1:]) for r in candidates])
    dif = c[:, None, :] - c[None, :, :]
    dist = np.linalg.norm(dif, axis=2)
    dx = dif[
        (dist > 75) & (dist < 115) & (dif[:, :, 0] > 70) & (abs(dif[:, :, 1]) < 20)
    ]
    dy = dif[
        (dist > 75) & (dist < 115) & (dif[:, :, 1] > 70) & (abs(dif[:, :, 0]) < 20)
    ]
    if not len(dx) or not len(dy):
        raise ValueError("Could not identify the calibration grid axes.")
    B = np.column_stack([np.median(dx, 0), np.median(dy, 0)])
    big = np.flatnonzero(sizes > 60)
    if not len(big):
        raise ValueError("The large central calibration square was not detected.")
    origin = c[big[np.argmin(np.linalg.norm(c[big] - np.median(c, axis=0), axis=1))]]
    f = (c - origin) @ np.linalg.inv(B).T
    g = np.rint(f).astype(int)
    err = np.linalg.norm(f - g, axis=1)
    return B, origin, g, err


MODELS = ["rigid", "similarity", "affine", "homography"]


def robust_line(t, z):
    X = np.column_stack((np.ones(len(t)), t))
    beta = np.linalg.lstsq(X, z, rcond=None)[0]
    for _ in range(5):
        r = z - X @ beta
        w = np.minimum(1, 0.5 / np.maximum(abs(r), 1e-9))
        beta = np.linalg.lstsq(X * w[:, None] ** 0.5, z * w**0.5, rcond=None)[0]
    return beta, float(np.sqrt(np.mean((z - X @ beta) ** 2)))


def refine(a, c, w, h, B):
    # Local axes follow lattice; line intersections give measured corners.
    u = B[:, 0] / np.linalg.norm(B[:, 0])
    v = np.array([-u[1], u[0]])
    Q = np.column_stack((u, v))
    half = (w + h) / 4 / (abs(u[0]) + abs(u[1]))
    lines = []
    quality = []
    for axis, sign in [(1, -1), (0, 1), (1, 1), (0, -1)]:
        t = np.linspace(-0.65 * half, 0.65 * half, max(15, int(half * 1.3)))
        d = np.arange(max(0, half - 12), half + 17, 0.25)
        xy = np.zeros((len(t), len(d), 2))
        xy[:, :, axis] = sign * d[None, :]
        xy[:, :, 1 - axis] = t[:, None]
        xy = xy @ Q.T + c
        vals = ndi.map_coordinates(
            a, [xy[:, :, 1], xy[:, :, 0]], order=1, mode="nearest"
        )
        inner = np.median(vals[:, d < half - 5], axis=1)
        outer = np.median(vals[:, d > half + 8], axis=1)
        level = (inner + outer) / 2
        ts = []
        zs = []
        for k, row in enumerate(vals):
            if outer[k] - inner[k] < 4:
                continue
            ix = np.flatnonzero((row[:-1] < level[k]) & (row[1:] >= level[k]))
            if not len(ix):
                continue
            j = ix[np.argmin(abs(d[ix] - half))]
            cross = d[j] + 0.25 * (level[k] - row[j]) / (row[j + 1] - row[j])
            if abs(cross - half) <= 10:
                ts.append(t[k])
                zs.append(sign * cross)
        if len(ts) < 8:
            raise ValueError("insufficient edge profiles")
        (b, m), err = robust_line(np.asarray(ts), np.asarray(zs))
        quality.append(err)
        normal = np.zeros(2)
        normal[axis] = 1
        normal[1 - axis] = -m
        lines.append((normal, b))
    corners = []
    for i, j in [(0, 3), (0, 1), (2, 1), (2, 3)]:
        corners.append(
            np.linalg.solve(
                np.stack([lines[i][0], lines[j][0]]), [lines[i][1], lines[j][1]]
            )
        )
    corners = np.array(corners) @ Q.T + c
    center = corners.mean(axis=0)
    mids = (corners + np.roll(corners, -1, axis=0)) / 2
    return np.vstack((center, corners, mids)), max(quality)


def extract(a):
    cand = detect(a)
    B, origin, g, e = grid(cand)
    out = {}
    rejected = []
    for i, (c, w, h) in enumerate(cand):
        key = tuple(map(int, g[i]))
        if e[i] >= 0.18:
            rejected.append((c, "off_grid"))
            continue
        try:
            pts, q = refine(a, c, w, h, B)
        except (ValueError, np.linalg.LinAlgError):
            rejected.append((c, "edge_failure"))
            continue
        if key in out:
            rejected.append((c, "duplicate_grid"))
            continue
        out[key] = (pts, q)
    return out, rejected, B


def matrix(par, model):
    if model in ("rigid", "similarity"):
        ang, tx, ty = par[:3]
        s = np.exp(par[3]) if model == "similarity" else 1.0
        c = np.cos(ang) * s
        si = np.sin(ang) * s
        return np.array([[c, -si, tx], [si, c, ty], [0, 0, 1.0]])
    if model == "affine":
        return np.r_[par.reshape(2, 3), [[0, 0, 1]]]
    return np.r_[par, 1.0].reshape(3, 3)


def project(H, p):
    q = p @ H[:2, :2].T + H[:2, 2]
    den = p @ H[2, :2] + H[2, 2]
    return q / den[..., None]


def fit(src, dst, model, center, scale):
    x = (src - center) / scale
    y = (dst - center) / scale
    # Centre is a more illumination-stable observation; other 8 locations
    # jointly have equal weight to the centre. No box exceeds another's weight.
    weights = np.array([1] + [1 / np.sqrt(8)] * 8)[None, :, None]
    init = {
        "rigid": [0, 0, 0],
        "similarity": [0, 0, 0, 0],
        "affine": [1, 0, 0, 0, 1, 0],
        "homography": [1, 0, 0, 0, 1, 0, 0, 0],
    }[model]

    def residual(p):
        return ((project(matrix(p, model), x) - y) * scale * weights).ravel()

    opt = least_squares(residual, init, loss="soft_l1", f_scale=0.65, max_nfev=150)
    N = np.array(
        [
            [1 / scale, 0, -center[0] / scale],
            [0, 1 / scale, -center[1] / scale],
            [0, 0, 1],
        ]
    )
    H = np.linalg.inv(N) @ matrix(opt.x, model) @ N
    return H / H[2, 2]


def metrics(err):
    err = np.asarray(err).ravel()
    return dict(
        mean=float(err.mean()),
        rmse=float(np.sqrt(np.mean(err**2))),
        p95=float(np.percentile(err, 95)),
        max=float(err.max()),
    )


def errors(H, s, d):
    return np.linalg.norm(project(H, s) - d, axis=-1)


def split_indices(keys):
    # Interleaved spatial holdouts, deterministic seed; big landmarks may be
    # held out as well. Selection and test are disjoint.
    rng = np.random.default_rng(42)
    ix = rng.permutation(len(keys))
    n = len(ix)
    return ix[: int(0.6 * n)], ix[int(0.6 * n) : int(0.8 * n)], ix[int(0.8 * n) :]


def parameters(H, c):
    d = project(H, c) - c
    eps = 0.01
    J = np.column_stack(
        [
            (project(H, c + np.eye(2)[i] * eps) - project(H, c - np.eye(2)[i] * eps))
            / (2 * eps)
            for i in range(2)
        ]
    )
    U, S, V = np.linalg.svd(J)
    R = U @ V
    angle = np.degrees(np.arctan2(R[1, 0], R[0, 0]))
    stretch = V.T @ np.diag(S) @ V
    return dict(
        dx_px=float(d[0]),
        dy_px=float(d[1]),
        x_direction="right" if d[0] > 0 else "left",
        y_direction="down" if d[1] > 0 else "up",
        rotation_deg_clockwise=float(angle),
        rotation_direction="clockwise" if angle > 0 else "anticlockwise",
        scale_x=float(stretch[0, 0]),
        scale_y=float(stretch[1, 1]),
        shear=float(stretch[0, 1]),
        principal_scale_min=float(min(S)),
        principal_scale_max=float(max(S)),
    )
