"""
High-Speed Gaming "Skating" (Lift -> Fast Landing) A/B Verification Harness.
Tests all 4 LandingPredMode settings directly through the standalone libnavi.dll:
  - off          (baseline: standard 3x3 only, fails at >2 px/frame landing)
  - proj1d       (Plan 1: dual-axis 1D projection + Top-2x2 2D verify)
  - pyramid      (Plan 2: 2x2 raw downsampled pyramid + 3x3 refine)
  - sparse_probe (Plan 3: cross-frame history + spiral sparse probe, <=9 evals/f)
"""

import ctypes
import os
import sys
import tempfile
import time
import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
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


class OpmIntStat(ctypes.Structure):
    _fields_ = [
        ("nFrames", ctypes.c_int),
        ("curVel", OpmDelta),
        ("unitCurVel", OpmDelta),
        ("sumAbsFeat", ctypes.c_int),
        ("autoCor", ctypes.c_int),
        ("maxCrossCor", ctypes.c_int),
        ("updateFrame", ctypes.c_char),
        ("powerState", ctypes.c_int),
        ("liftState", ctypes.c_int),
        ("naviState", ctypes.c_int),
        ("hardState", ctypes.c_int),
        ("featUBCnt", ctypes.c_int),
        ("featLBCnt", ctypes.c_int),
        ("featMax", ctypes.c_int),
        ("featMin", ctypes.c_int),
        ("alignShiftBit", ctypes.c_int),
        ("yMean8", ctypes.c_int),
        ("yFarMean8", ctypes.c_int),
        ("yNearMean8", ctypes.c_int),
        ("yDiffMaxMean8", ctypes.c_int),
        ("latchLift", ctypes.c_char),
        ("latchLowTexture", ctypes.c_char),
        ("dbgMsg", ctypes.c_int * 64),
    ]


class OpmUsrStat(ctypes.Structure):
    _fields_ = [
        ("op_state", ctypes.c_uint8),
        ("is_lifted", ctypes.c_uint8),
        ("is_lowtexture", ctypes.c_uint8),
        ("idx_speed", ctypes.c_uint8),
        ("idx_iq_autoCor", ctypes.c_uint8),
        ("idx_iq_sumAbsFeat0", ctypes.c_uint8),
        ("idx_iq_sumAbsFeat1", ctypes.c_uint8),
        ("idx_shutter", ctypes.c_uint8),
        ("mean8", ctypes.c_uint8),
        ("delta_x", ctypes.c_int16),
        ("delta_y", ctypes.c_int16),
    ]


def make_mousepad_surface(seed=123, size=512):
    """Generate realistic broadband mousepad micro-texture (10-bit 0..1023)."""
    rng = np.random.default_rng(seed)
    white = rng.normal(0.0, 1.0, size=(size, size))
    # Combine coarse grain + medium fiber + fine speckle (broadband like QCK mousepad)
    f = np.fft.fft2(white)
    ky = np.fft.fftfreq(size)[:, None]
    kx = np.fft.fftfreq(size)[None, :]
    kr = np.hypot(kx, ky)
    band = np.exp(-((kr - 0.14) / 0.10) ** 2) + 0.5 * np.exp(-((kr - 0.05) / 0.04) ** 2)
    tex = np.real(np.fft.ifft2(f * band))
    tex = (tex - tex.mean()) / (tex.std() + 1e-6)
    img = np.clip(512.0 + tex * 140.0, 40, 980).astype(np.int16)
    return img


def extract_crop(surface, x, y, w=40, h=40):
    sz = surface.shape[0]
    xs = (np.arange(w) + int(x)) % sz
    ys = (np.arange(h) + int(y)) % sz
    return np.ascontiguousarray(surface[np.ix_(ys, xs)], dtype=np.int16)


def run_skating_case(lib, surface, mode_name, true_vx, true_vy, pre_vx=0, pre_vy=0):
    """
    Simulate:
      - 5 pre-lift frames moving at (pre_vx, pre_vy)
      - 5 lifted airborne frames (all zeros -> SuperLow lift!)
      - 30 landed frames moving continuously at high speed (true_vx, true_vy) px/frame
    Note: image crop shifts by (img_vx, img_vy) = (-mouse_vx, -mouse_vy);
          since InvertAxisX/Y=1, DLL output delta aligns with (-img_vx, -img_vy) = (true_vx, true_vy).
    """
    # Mouse moving +dx shifts the sensor window by +dx over the fixed surface,
    # making texture appear to shift by -dx in camera coords.
    # With InvertAxisX=1, InvertAxisY=1, DLL output equals +dx (mouse motion).
    img_vx, img_vy = true_vx, true_vy
    pre_ivx, pre_ivy = pre_vx, pre_vy

    with tempfile.TemporaryDirectory() as td:
        cfg_path = os.path.join(td, "skate.cfg")
        with open(cfg_path, "w", encoding="utf-8") as f:
            f.write(
                "CountPerInch : 0\n"
                "MinSubPelBit : 4\n"
                "FpnMode : none\n"
                "FilterType : box2_saddle3\n"
                "FeatureBits : 4\n"
                "FeatureShift : 5\n"
                "SubpixelMode : parabolic_2d_decomp\n"
                "CoastSharpThdQ8 : 0\n"
                "OnlineCsbcMode : off\n"
                "SurfaceMode : manual\n"
                "InvertAxisX : 1\n"
                "InvertAxisY : 1\n"
                f"LandingPredMode : {mode_name}\n"
                "LandingMaxRange : 14\n"
                "LandingConfirmFrames : 2\n"
                "LandingSimThdQ6 : 20\n"
                "LandingMaxFrames : 24\n"
            )

        h = lib.optmouse_create()
        argv_list = [b"skate.exe", b"-c", cfg_path.encode("utf-8")]
        argv = (ctypes.c_char_p * len(argv_list))(*argv_list)
        assert lib.optmouse_parse_config(h, len(argv_list), argv, None, None) == 0
        assert lib.optmouse_open(h, 4000) == 0

        delta = OpmDelta()
        istat = OpmIntStat()
        ustat = OpmUsrStat()

        cx, cy = 100, 100
        # 1) Pre-lift phase (smooth ramp to pre_vx, pre_vy so tracker builds real velocity before lift)
        for fi in range(16):
            fr = extract_crop(surface, cx, cy)
            pl = Plane(fr.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)), 40, 40, 40, 10, fi, 0, 1.0)
            lib.optmouse_perform(h, ctypes.byref(pl), ctypes.byref(delta))
            ramp = min(1.0, (fi + 1) / 10.0)
            cx += int(round(pre_ivx * ramp))
            cy += int(round(pre_ivy * ramp))

        # 2) Lifted phase (5 dark frames)
        air = np.zeros((40, 40), dtype=np.int16)
        for fi in range(16, 21):
            pl = Plane(air.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)), 40, 40, 40, 10, fi, 0, 1.0)
            lib.optmouse_perform(h, ctypes.byref(pl), ctypes.byref(delta))

        # 3) High-speed landing phase (70 frames to accommodate full sparse probe sweep on extreme diag)
        cx, cy = 220, 220
        post_errs = []
        t0 = time.perf_counter()
        for k in range(70):
            fr = extract_crop(surface, cx, cy)
            pl = Plane(fr.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)), 40, 40, 40, 10, 21 + k, 0, 1.0)
            lib.optmouse_perform(h, ctypes.byref(pl), ctypes.byref(delta))
            lib.opm_get_stats(h, ctypes.byref(istat), ctypes.byref(ustat))
            # After lock (last 10 frames), measure pixel velocity accuracy (CountPerInch=0 => 1/16 px units)
            if k >= 60:
                meas_vx = delta.x / 16.0
                meas_vy = delta.y / 16.0
                post_errs.append(np.hypot(meas_vx - true_vx, meas_vy - true_vy))
            cx += img_vx
            cy += img_vy
        avg_us = (time.perf_counter() - t0) * 1e6 / 70.0

        locks = istat.dbgMsg[7]
        lock_f = istat.dbgMsg[8]
        ovf = istat.dbgMsg[5]
        lib.optmouse_close(h)

    mean_err = float(np.mean(post_errs))
    return mean_err, locks, lock_f, avg_us, ovf


def main():
    if not os.path.exists(DLL_PATH):
        print(f"[ERROR] Missing DLL: {DLL_PATH}")
        return 1

    lib = ctypes.CDLL(DLL_PATH)
    lib.optmouse_create.restype = ctypes.c_void_p
    lib.optmouse_parse_config.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_char_p), ctypes.c_void_p, ctypes.c_void_p]
    lib.optmouse_open.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.optmouse_perform.argtypes = [ctypes.c_void_p, ctypes.POINTER(Plane), ctypes.POINTER(OpmDelta)]
    lib.opm_get_stats.argtypes = [ctypes.c_void_p, ctypes.POINTER(OpmIntStat), ctypes.POINTER(OpmUsrStat)]
    lib.optmouse_close.argtypes = [ctypes.c_void_p]

    surf = make_mousepad_surface()

    cases = [
        ("Still (0, 0)",            0,  0,  0,  0),
        ("Mid (5, 2) ~25 ips",      5,  2,  0,  0),
        ("Fast X (10, 0) ~47 ips", 10,  0,  0,  0),
        ("Back-Forth (-12, 0)",   -12,  0, 12,  0),
        ("Fast Diag (9, -7) ~54ips",9, -7,  0,  0),
    ]
    modes = ["off", "proj1d", "pyramid", "sparse_probe"]

    print("======================================================================================================")
    print(" High-Speed Gaming Skating (Lift -> Fast Landing) A/B Comparison via 70KB Standalone libnavi.dll")
    print("======================================================================================================")
    print(f"{'Scenario':<25} | {'Mode':<12} | {'PostLockErr(px)':>15} | {'LockFrames':>10} | {'Avg(us/f)':>9} | {'Ovf':>3} | {'Result'}")
    print("-" * 102)

    all_pass = True
    for cname, vx, vy, pvx, pvy in cases:
        for m in modes:
            err, locks, lock_f, avg_us, ovf = run_skating_case(lib, surf, m, vx, vy, pvx, pvy)
            ok = (err < 0.25 and ovf == 0)
            if m != "off" and not ok:
                all_pass = False
            tag = "PASS" if ok else ("FAIL(expected)" if m == "off" and (abs(vx) > 2 or abs(vy) > 2) else "FAIL")
            print(f"{cname:<25} | {m:<12} | {err:>15.4f} | {lock_f:>10d} | {avg_us:>9.1f} | {ovf:>3d} | {tag}")
        print("-" * 102)

    print("OVERALL PLAN 1/2/3 RESULT:", "ALL PASS (Overflow=0)" if all_pass else "SOME FAILED")
    return 0 if all_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
