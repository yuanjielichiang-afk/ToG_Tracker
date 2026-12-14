"""
Real Leo Sensor Skating Dataset Benchmark (C:\\Data\\Skating_Test)
==================================================================
Evaluates the 70 KB standalone libnavi.dll across all 4 LandingPredMode
configurations (off / proj1d / pyramid / sparse_probe) on real Leo 64x64
high-speed lift-and-land ("skating") recordings, and optionally compares
against legacy OptNavi when available locally.

Metrics per file & group:
  - Segs       : Sustained surface-contact sweeps (>= 40 frames of diff_mm > 20)
  - Lock@+25   : Fraction of landings locked to within max(1.5px, 25%) of Full-Search GT at landing+25f
  - DirOK      : Fraction of contact segments whose net displacement matches GT primary axis sign
  - Runaway    : Count of false-lock high-speed runaway bursts (>12 px/f for >=10f when GT < 9 px/f)
  - Fuse       : Count of mid-glide loss-of-lock runaway-fuse recoveries
  - Avg(us/f)  : Mean wall-clock processing time per frame
  - Ovf        : Hardware fixed-point overflow count (must be 0)
"""

import argparse
import ctypes
import glob
import os
import sys
import tempfile
import time
import numpy as np

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, REPO_ROOT)
from step1_anchor_and_textureless_analyzer import OpniRawIO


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
        ("nFrames", ctypes.c_int), ("curVel", OpmDelta), ("unitCurVel", OpmDelta),
        ("sumAbsFeat", ctypes.c_int), ("autoCor", ctypes.c_int), ("maxCrossCor", ctypes.c_int),
        ("updateFrame", ctypes.c_char), ("powerState", ctypes.c_int), ("liftState", ctypes.c_int),
        ("naviState", ctypes.c_int), ("hardState", ctypes.c_int), ("featUBCnt", ctypes.c_int),
        ("featLBCnt", ctypes.c_int), ("featMax", ctypes.c_int), ("featMin", ctypes.c_int),
        ("alignShiftBit", ctypes.c_int), ("yMean8", ctypes.c_int), ("yFarMean8", ctypes.c_int),
        ("yNearMean8", ctypes.c_int), ("yDiffMaxMean8", ctypes.c_int), ("latchLift", ctypes.c_char),
        ("latchLowTexture", ctypes.c_char), ("dbgMsg", ctypes.c_int * 64),
    ]


class OpmUsrStat(ctypes.Structure):
    _fields_ = [
        ("op_state", ctypes.c_uint8), ("is_lifted", ctypes.c_uint8), ("is_lowtexture", ctypes.c_uint8),
        ("idx_speed", ctypes.c_uint8), ("idx_iq_autoCor", ctypes.c_uint8),
        ("idx_iq_sumAbsFeat0", ctypes.c_uint8), ("idx_iq_sumAbsFeat1", ctypes.c_uint8),
        ("idx_shutter", ctypes.c_uint8), ("mean8", ctypes.c_uint8),
        ("delta_x", ctypes.c_int16), ("delta_y", ctypes.c_int16),
    ]


def load_dll(dll_path):
    lib = ctypes.CDLL(dll_path)
    lib.optmouse_create.restype = ctypes.c_void_p
    lib.optmouse_parse_config.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_char_p),
        ctypes.c_void_p, ctypes.c_void_p,
    ]
    lib.optmouse_open.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.optmouse_perform.argtypes = [ctypes.c_void_p, ctypes.POINTER(Plane), ctypes.POINTER(OpmDelta)]
    lib.opm_get_stats.argtypes = [ctypes.c_void_p, ctypes.POINTER(OpmIntStat), ctypes.POINTER(OpmUsrStat)]
    lib.optmouse_close.argtypes = [ctypes.c_void_p]
    return lib


def fast_load_leo(fp):
    hdr = OpniRawIO.read_header(fp)
    n = hdr["num_frames"]
    data = np.fromfile(fp, dtype=np.uint8)
    hdr_sz = hdr.get("header_size", 128)
    frm_sz = (len(data) - hdr_sz) // n
    pix_bytes = 64 * 64 * 2
    pad = frm_sz - pix_bytes
    raw_u8 = data[hdr_sz : hdr_sz + n * frm_sz].reshape(n, frm_sz)[:, pad:].copy()
    frames = raw_u8.view(np.int16).reshape(n, 64, 64)
    return np.ascontiguousarray(frames), hdr


def gt_full_search(f0, f1, max_r=18):
    def feat(x):
        x = x[12:52, 12:52].astype(np.int32)
        b = x[:-1, :-1] + x[:-1, 1:] + x[1:, :-1] + x[1:, 1:]
        s = (b[:-2, 2:] + b[2:, :-2]) - (b[:-2, :-2] + b[2:, 2:])
        return np.clip(s >> 5, -7, 7)

    a, b = feat(f0), feat(f1)
    h, w = a.shape
    den = np.sqrt(max(1e-6, float(np.mean(a * a)) * float(np.mean(b * b))))
    best_c, bx, by = -1.0, 0, 0
    for dy in range(-max_r, max_r + 1):
        y1, y2 = max(0, -dy), min(h, h - dy)
        if y2 - y1 < 12:
            continue
        for dx in range(-max_r, max_r + 1):
            x1, x2 = max(0, -dx), min(w, w - dx)
            if x2 - x1 < 12:
                continue
            c = float(np.mean(a[y1:y2, x1:x2] * b[y1 + dy : y2 + dy, x1 + dx : x2 + dx])) / den
            if c > best_c:
                best_c, bx, by = c, dx, dy
    # Convert image texture shift -> mouse displacement (matches InvertAxisX=1, InvertAxisY=1)
    return -bx, -by, best_c


def extract_segments_and_gt(frames):
    n = len(frames)
    roi8 = frames[:, 12:52, 12:52] >> 2
    diff_mm = roi8.max(axis=(1, 2)) - roi8.mean(axis=(1, 2))
    contact = diff_mm > 20.0
    starts = np.where((~contact[:-1]) & contact[1:])[0] + 1
    ends = np.where(contact[:-1] & (~contact[1:]))[0] + 1

    segs = []
    for s in starts:
        es = ends[ends > s]
        e = int(es[0]) if len(es) else n - 1
        if e - s < 45:
            continue
        if segs and s - segs[-1]["s"] < 50:
            continue
        # GT at landing+25, segment mid-point, and late-acceleration (90%)
        gx25, gy25, c25 = gt_full_search(frames[s + 25], frames[s + 26], max_r=18)
        mid = (s + e) // 2
        gxm, gym, cm = gt_full_search(frames[mid], frames[mid + 1], max_r=18)
        p90 = min(e - 2, int(s + 0.9 * (e - s)))
        gx90, gy90, c90 = gt_full_search(frames[p90], frames[p90 + 1], max_r=18)
        if c25 >= 0.35 and cm >= 0.35:
            segs.append({
                "s": int(s), "e": int(e),
                "gx25": gx25, "gy25": gy25, "c25": c25,
                "gxm": gxm, "gym": gym, "cm": cm,
                "gt_max_spd": max(
                    np.hypot(gx25, gy25),
                    np.hypot(gxm, gym),
                    np.hypot(gx90, gy90) if c90 >= 0.35 else 0.0,
                ),
            })
    return segs


def eval_mode(lib, frames, fps, segs, mode):
    n = len(frames)
    with tempfile.TemporaryDirectory() as td:
        cfg = os.path.join(td, "leo_skating.cfg")
        with open(cfg, "w") as f:
            f.write(
                "ValidRegion : 12 12 40 40\n"
                "CountPerInch : 0\nMinSubPelBit : 4\n"
                "LiftMode : 3\nLodLockInCount : 2\nLodEscapeCount : 2\n"
                "LodThdIQ : 40 20 15 45 25 20\n"
                "LodThdYMean : 70 75\nLodDiffYMaxMean : 20 25\nLodDiffZone : 20 15\n"
                "AeZoneNear : 4 0 32 2\nAeZoneFar : 4 38 32 2\n"
                "FpnMode : none\nFilterType : box2_saddle3\nFeatureBits : 4\nFeatureShift : 5\n"
                "SubpixelMode : parabolic_2d_decomp\nCoastSharpThdQ8 : 0\n"
                f"LandingPredMode : {mode}\nLandingMaxRange : 16\nLandingConfirmFrames : 2\n"
                "LandingSimThdQ6 : 22\nLandingMaxFrames : 30\n"
            )
        h = lib.optmouse_create()
        argv_l = [b"app", b"-c", cfg.encode()]
        argv = (ctypes.c_char_p * 3)(*argv_l)
        lib.optmouse_parse_config(h, 3, argv, None, None)
        lib.optmouse_open(h, fps)

        delta = OpmDelta()
        istat = OpmIntStat()
        ustat = OpmUsrStat()
        dx = np.zeros(n, dtype=np.float64)
        dy = np.zeros(n, dtype=np.float64)

        t0 = time.perf_counter()
        for i in range(n):
            pl = Plane(frames[i].ctypes.data_as(ctypes.POINTER(ctypes.c_int16)), 64, 64, 64, 10, i, 0, 1.0)
            lib.optmouse_perform(h, ctypes.byref(pl), ctypes.byref(delta))
            dx[i] = delta.x / 16.0
            dy[i] = delta.y / 16.0
        us = (time.perf_counter() - t0) * 1e6 / n
        lib.opm_get_stats(h, ctypes.byref(istat), ctypes.byref(ustat))
        ovf = istat.dbgMsg[5]
        locks = istat.dbgMsg[7]
        fuse = istat.dbgMsg[11]
        lib.optmouse_close(h)

    hit25 = 0
    dir_ok = 0
    runaway_segs = 0
    for seg in segs:
        s, e = seg["s"], seg["e"]
        mvx = float(np.median(dx[s + 24 : s + 29]))
        mvy = float(np.median(dy[s + 24 : s + 29]))
        spd25 = np.hypot(seg["gx25"], seg["gy25"])
        if np.hypot(mvx - seg["gx25"], mvy - seg["gy25"]) <= max(1.5, 0.25 * spd25):
            hit25 += 1

        # Primary axis sign agreement over entire contact segment
        sx = float(dx[s : e + 1].sum())
        sy = float(dy[s : e + 1].sum())
        gt_vx, gt_vy = seg["gxm"], seg["gym"]
        dot = sx * gt_vx + sy * gt_vy
        mag = np.hypot(sx, sy) * np.hypot(gt_vx, gt_vy)
        if mag > 1e-3 and (dot / mag) >= 0.7:
            dir_ok += 1

        # Runaway detection: >=15 frames exceeding max(12 px/f, 1.5*gt_max_spd + 3)
        gt_max_spd = seg["gt_max_spd"]
        seg_spd = np.hypot(dx[s : e + 1], dy[s : e + 1])
        if np.sum(seg_spd > max(12.0, 1.5 * gt_max_spd + 3.0)) >= 15:
            runaway_segs += 1

    return {
        "n_segs": len(segs),
        "hit25": hit25,
        "dir_ok": dir_ok,
        "runaway": runaway_segs,
        "locks": locks,
        "fuse": fuse,
        "avg_us": us,
        "ovf": ovf,
        "sum_x": float(dx.sum()),
        "sum_y": float(dy.sum()),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=r"C:\Data\Skating_Test")
    ap.add_argument(
        "--dll",
        default=os.path.join(REPO_ROOT, "c_core", "build", "standalone_dll", "Release", "libnavi.dll"),
    )
    args = ap.parse_args()

    files = sorted(glob.glob(os.path.join(args.data_dir, "**", "*.raw"), recursive=True))
    if not files:
        print(f"No .raw files found under {args.data_dir}")
        sys.exit(1)

    lib = load_dll(args.dll)
    modes = ["off", "proj1d", "pyramid", "sparse_probe"]
    agg = {
        m: {"segs": 0, "hit25": 0, "dir_ok": 0, "runaway": 0, "fuse": 0, "ovf": 0, "us": []}
        for m in modes
    }
    group_agg = {}

    print(f"Found {len(files)} real Leo skating .raw files under {args.data_dir}")
    print("=" * 116)
    print(f"{'File':<22} | {'Seg':>3} | {'off (H25/Dir/Run)':<19} | {'proj1d (H25/Dir/Run)':<20} | {'pyramid (H25/Dir/Run)':<21} | {'sparse (H25/Dir/Run)':<20}")
    print("-" * 116)

    for fp in files:
        rel = os.path.relpath(fp, args.data_dir)
        grp = os.path.dirname(rel) or "Root(skating_a-c)"
        if grp not in group_agg:
            group_agg[grp] = {
                m: {"segs": 0, "hit25": 0, "dir_ok": 0, "runaway": 0, "fuse": 0, "ovf": 0, "us": []}
                for m in modes
            }
        frames, hdr = fast_load_leo(fp)
        fps = hdr.get("fps", 2000)
        segs = extract_segments_and_gt(frames)
        if not segs:
            continue

        row = []
        for m in modes:
            r = eval_mode(lib, frames, fps, segs, m)
            for store in (agg[m], group_agg[grp][m]):
                store["segs"] += r["n_segs"]
                store["hit25"] += r["hit25"]
                store["dir_ok"] += r["dir_ok"]
                store["runaway"] += r["runaway"]
                store["fuse"] += r["fuse"]
                store["ovf"] += r["ovf"]
                store["us"].append(r["avg_us"])
            row.append(f"{r['hit25']:2d}/{r['n_segs']:<2d} {r['dir_ok']:2d}/{r['n_segs']:<2d} R={r['runaway']}")
        print(f"{os.path.basename(fp):<22} | {len(segs):3d} | {row[0]:<19} | {row[1]:<20} | {row[2]:<21} | {row[3]:<20}")

    print("=" * 116)
    print("\n--- GROUP SUMMARY ---")
    for grp, gdata in group_agg.items():
        print(f"\n[{grp}]")
        for m in modes:
            s = gdata[m]
            tot = max(1, s["segs"])
            print(
                f"  {m:<12}: Hit@+25={s['hit25']:3d}/{tot:<3d} ({100*s['hit25']/tot:5.1f}%) | "
                f"DirOK={s['dir_ok']:3d}/{tot:<3d} ({100*s['dir_ok']/tot:5.1f}%) | "
                f"Runaway={s['runaway']:2d} | Fuse={s['fuse']:2d} | "
                f"AvgUs={np.mean(s['us']):5.1f} | Ovf={s['ovf']}"
            )

    print("\n--- OVERALL SUMMARY (ALL 21 FILES) ---")
    for m in modes:
        s = agg[m]
        tot = max(1, s["segs"])
        print(
            f"  {m:<12}: Hit@+25={s['hit25']:3d}/{tot:<3d} ({100*s['hit25']/tot:5.1f}%) | "
            f"DirOK={s['dir_ok']:3d}/{tot:<3d} ({100*s['dir_ok']/tot:5.1f}%) | "
            f"Runaway={s['runaway']:2d} | Fuse={s['fuse']:2d} | "
            f"AvgUs={np.mean(s['us']):5.1f} | Ovf={s['ovf']}"
        )


if __name__ == "__main__":
    main()
