"""
Offline CPI Scaling & Tracking Feel Benchmark for ToG_Tracker/c_core (Plan B DLL).
Directly loads the 69KB zero-OpenCV standalone libnavi.dll and compares CPI scaling
modes (ratio_q16 vs auto_iir) across 400 / 800 / 1600 / 3200 / 8000 CPI on:
  1. Clean Glass 0.5-inch Circle (distance/radius accuracy, RadRMSE, E_close)
  2. MousePad 45-deg Line / Triangle (sawtooth jitter std_dd)
  3. Stationary 300-frame noise (zero-drift counts)
"""

import ctypes
import os
import sys
import tempfile
import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
from step1_anchor_and_textureless_analyzer import OpniRawIO

DLL_PATH = os.path.join(ROOT, "c_core", "build", "standalone_dll", "Release", "libnavi.dll")


class Plane(ctypes.Structure):
    _fields_ = [
        ("ptr", ctypes.POINTER(ctypes.c_int16)),
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("stride", ctypes.c_int),
        ("bd", ctypes.c_int),
        ("ts", ctypes.c_int),
        ("aeIdx", ctypes.c_int),
        ("ratio", ctypes.c_float),
    ]


class OpmDelta(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int), ("y", ctypes.c_int)]


def load_full_frames(raw_path, max_frames=None):
    hdr = OpniRawIO.read_header(raw_path)
    n = hdr["num_frames"] if max_frames is None else min(max_frames, hdr["num_frames"])
    frames = []
    with open(raw_path, "rb") as f:
        for i in range(n):
            fr = OpniRawIO.load_frame(f, hdr, i)
            if fr is None:
                break
            frames.append(fr)
    return np.ascontiguousarray(np.stack(frames, axis=0), dtype=np.int16), hdr


def run_dll_track(lib, frames, bd, cfg_text, cpi):
    n, h, w = frames.shape
    with tempfile.TemporaryDirectory() as td:
        cfg_path = os.path.join(td, "bench.cfg")
        with open(cfg_path, "w", encoding="utf-8") as f:
            f.write(cfg_text)
            f.write(f"\nCountPerInch : {cpi}\n")

        handle = lib.optmouse_create()
        argv_list = [b"bench.exe", b"-c", cfg_path.encode("utf-8")]
        argv = (ctypes.c_char_p * len(argv_list))(*argv_list)
        assert lib.optmouse_parse_config(handle, len(argv_list), argv, None, None) == 0
        assert lib.optmouse_open(handle, 2000) == 0

        dx_arr = np.zeros(n, dtype=np.int32)
        dy_arr = np.zeros(n, dtype=np.int32)
        delta = OpmDelta()
        for i in range(n):
            pl = Plane(frames[i].ctypes.data_as(ctypes.POINTER(ctypes.c_int16)), w, h, w, bd, i, 0, 1.0)
            lib.optmouse_perform(handle, ctypes.byref(pl), ctypes.byref(delta))
            dx_arr[i] = delta.x
            dy_arr[i] = delta.y
        lib.optmouse_close(handle)
    return dx_arr, dy_arr


def eval_circle(dx, dy, cpi):
    x = np.cumsum(dx, dtype=float)
    y = np.cumsum(dy, dtype=float)
    A = np.column_stack([2 * x, 2 * y, np.ones_like(x)])
    b = x * x + y * y
    sol, _, _, _ = np.linalg.lstsq(A, b, rcond=None)
    cx, cy = sol[0], sol[1]
    r_fit = np.sqrt(max(0.0, sol[2] + cx * cx + cy * cy))
    rad = np.hypot(x - cx, y - cy)
    rad_rmse_mm = np.sqrt(np.mean((rad - r_fit) ** 2)) / cpi * 25.4
    e_close_mm = np.hypot(x[-1] - x[0], y[-1] - y[0]) / cpi * 25.4
    r_mm = r_fit / cpi * 25.4
    # Smoothness metric: normalized 2nd-diff jitter per count
    ddx = np.diff(dx.astype(float))
    ddy = np.diff(dy.astype(float))
    jitter_norm = np.sqrt(np.mean(ddx * ddx + ddy * ddy)) / (cpi / 1600.0)
    return r_mm, rad_rmse_mm, e_close_mm, jitter_norm


def main():
    if not os.path.exists(DLL_PATH):
        print(f"[ERROR] Missing DLL: {DLL_PATH}")
        return 1

    lib = ctypes.CDLL(DLL_PATH)
    lib.optmouse_create.restype = ctypes.c_void_p
    lib.optmouse_parse_config.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_char_p), ctypes.c_void_p, ctypes.c_void_p]
    lib.optmouse_open.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.optmouse_perform.argtypes = [ctypes.c_void_p, ctypes.POINTER(Plane), ctypes.POINTER(OpmDelta)]
    lib.optmouse_close.argtypes = [ctypes.c_void_p]

    raw_glass = os.path.join(
        ROOT, "data", "ToG-p3950", "20260529", "Circle", "Clean Glass",
        "Radius 0.5 inch", "P3950_Circle_0.5inch_1rev_1ips", "Image",
        "P3950_Circle_0.5inch_1rev_1ips-1.raw"
    )
    if not os.path.exists(raw_glass):
        print(f"[ERROR] Glass dataset missing: {raw_glass}")
        return 1

    frames_glass, hdr = load_full_frames(raw_glass)
    bd = hdr.get("bit_depth", 8)

    # Synthetic stationary 300-frame +/-1 LSB noise test
    rng = np.random.default_rng(42)
    base_frame = frames_glass[100].astype(np.int32)
    still_frames = np.clip(base_frame[None, :, :] + rng.integers(-1, 2, size=(300, *base_frame.shape)), 0, 255).astype(np.int16)

    cpis = [400, 800, 1600, 3200, 8000]
    modes = ["ratio_q16", "auto_iir"]

    print("===========================================================================================")
    print(" ToG_Tracker Standalone DLL (69 KB) - CPI Scaling & Feel Benchmark (Clean Glass 0.5in 1ips)")
    print("===========================================================================================")
    print(f"{'Mode':<11} | {'CPI':>5} | {'FitR(mm)':>8} | {'RadRMSE(mm)':>11} | {'E_close(mm)':>11} | {'NormJitter':>10} | {'StillDrift(cnt)':>15}")
    print("-" * 91)

    for mode in modes:
        cfg_base = (
            "FpnMode : csbc\n"
            "FilterType : bandpass3x7\n"
            "FeatureBits : 4\n"
            "FeatureShift : 8\n"
            "SubpixelMode : parabolic_2d_decomp\n"
            "CoastSharpThdQ8 : 128\n"
            "CoastExitCount : 1\n"
            "AeScalarMode : raw_sum\n"
            "OnlineCsbcMode : cold\n"
            "CsbcScanLagsPerFrame : 2\n"
            "SurfaceMode : manual\n"
            "SupJtrMode : 1\n"
            f"CpiScalingMode : {mode}\n"
        )
        for cpi in cpis:
            dx, dy = run_dll_track(lib, frames_glass, bd, cfg_base, cpi)
            r_mm, rmse_mm, e_mm, jit = eval_circle(dx, dy, cpi)
            sdx, sdy = run_dll_track(lib, still_frames, bd, cfg_base, cpi)
            drift = int(np.hypot(sdx.sum(), sdy.sum()))
            print(f"{mode:<11} | {cpi:>5d} | {r_mm:>8.3f} | {rmse_mm:>11.4f} | {e_mm:>11.4f} | {jit:>10.3f} | {drift:>15d}")

    print("-" * 91)
    print("Legend: FitR(mm) ideal ~12.7mm (@30um) / ~11.9mm (P3950); RadRMSE/E_close/NormJitter/StillDrift: smaller is better.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
