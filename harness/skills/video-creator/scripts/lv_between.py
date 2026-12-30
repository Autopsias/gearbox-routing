"""The frames between two drawn frames, made without Blender, as a game makes them.

While only the camera moves, Blender draws one frame in twelve (studio/scenes.py, keys_only) and tells for a grid of points where in the
room they lie. From that and the camera of each frame follows where every point of a drawn frame goes. A frame is the mean of the four
nearest drawn ones with the weights of a soft curve: the drawing noise is then the same in all frames, and nothing flickers."""

import io
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from lv_deps import dep

ROWS, COLS = 72, 128


def weights(u):
    """of the drawn frames -1, 0, 1 and 2 for a frame at the share u between 0 and 1"""
    return (1 - u) ** 3 / 6, (3 * u**3 - 6 * u**2 + 4) / 6, (-3 * u**3 + 3 * u**2 + 3 * u + 1) / 6, u**3 / 6


def jobs(runs):
    """[(frame, {drawn frame: weight})] for every frame of the runs, the drawn ones too"""
    out = []
    for r in runs:
        for i, (a, b) in enumerate(zip(r, r[1:])):
            for f in range(a, b + (i == len(r) - 2)):
                w: dict[int, float] = {}
                for j, v in enumerate(weights((f - a) / (b - a))):
                    k = r[min(len(r) - 1, max(0, i - 1 + j))]
                    w[k] = w.get(k, 0) + v
                out.append((f, {k: v for k, v in w.items() if v > 1e-3}))
    return out


def read(p, shape, kind):
    """a number file that came out of the sandbox: only numbers, only this shape"""
    np = dep("numpy")
    a = np.load(io.BytesIO(p.read_bytes()), allow_pickle=False)
    if a.dtype != kind or len(a.shape) != len(shape) or any(s and s != n for s, n in zip(shape, a.shape)) or not np.isfinite(a).all():
        raise SystemExit(f"{p.name}: not the numbers that the program writes")
    return a


def fill(d):
    """Makes the missing frames in folder d and removes the number files. Returns how many frames Blender did not draw."""
    d = Path(d)
    if not (d / "runs.npy").exists():
        return 0
    np, cv = dep("numpy"), dep("cv2")
    cv.setNumThreads(1)
    runs: dict[int, list[int]] = {}
    for i, k in read(d / "runs.npy", (0, 2), np.int32):
        runs.setdefault(int(i), []).append(int(k))
    cams, todo, drawn = read(d / "cameras.npy", (0, 4, 4), np.float32), jobs(runs.values()), {k for r in runs.values() for k in r}
    room = {k: read(d / f"w{k:05d}.npy", (ROWS, COLS, 3), np.float32).reshape(-1, 3) for k in drawn}
    pic = {k: cv.imread(str(d / f"{k:05d}.jpg")).astype(np.float32) for k in drawn}
    if pic:
        h, w = next(iter(pic.values())).shape[:2]
        gx, gy = np.meshgrid(np.arange(COLS, dtype=np.float32), np.arange(ROWS, dtype=np.float32))
        x, y = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
        fine = (x + 0.5) * COLS / w - 0.5, (y + 0.5) * ROWS / h - 0.5

    def at(a, u, v):
        return cv.remap(a, u, v, cv.INTER_LINEAR, borderMode=cv.BORDER_REPLICATE)

    def moved(k, f):
        """the drawn frame k as the camera of frame f sees it"""
        q = np.c_[room[k], np.ones(len(room[k]), np.float32)] @ cams[f].T
        dx = (((q[:, 0] / q[:, 3] + 1) / 2 * COLS - 0.5).reshape(ROWS, COLS) - gx).astype(np.float32)
        dy = (((1 - q[:, 1] / q[:, 3]) / 2 * ROWS - 0.5).reshape(ROWS, COLS) - gy).astype(np.float32)
        u, v = gx - dx, gy - dy
        for _ in range(4):  # dx, dy say where a point goes; wanted is where it comes from
            u, v = gx - at(dx, u, v), gy - at(dy, u, v)
        return cv.remap(pic[k], x + at(u - gx, *fine) * w / COLS, y + at(v - gy, *fine) * h / ROWS, cv.INTER_CUBIC, borderMode=cv.BORDER_REPLICATE)

    def one(job):
        f, mix = job
        out = sum((pic[k] if k == f else moved(k, f)) * v for k, v in mix.items())
        cv.imwrite(str(d / f"{f:05d}.jpg"), np.clip(out, 0, 255).astype(np.uint8), [cv.IMWRITE_JPEG_QUALITY, 95])

    with ThreadPoolExecutor(min(4, os.cpu_count() or 1)) as ex:
        list(ex.map(one, todo))
    for p in [*d.glob("w*.npy"), d / "cameras.npy", d / "runs.npy"]:
        p.unlink()
    return len(todo) - len(drawn)
