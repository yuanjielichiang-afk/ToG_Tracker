"""
========================================================================================
v3 Ablation Study: 0-mul 等向微塵強化濾波器雙戰場對決
========================================================================================
對齊 L1 範數 (L1/2^base_sh8 ~ 8~11) 後，於雙戰場全面比較 7 種濾波器：
  - bandpass3x7    (基準, 2 LB, 0-mul CSD, L1=288, base_sh8=5)
  - bandpass3x7_r0 (逐列零和雙消失矩, 2 LB, 0-mul CSD, L1=176, base_sh8=4)
  - box2_lap4      (Box2+Lap4 等向核, 3 LB, 0-mul, L1=16, base_sh8=1)
  - box2_lap8      (Box2+Lap8 雙環等向核, 3 LB, 0-mul, L1=40, base_sh8=2)
  - dog5x5_zn      (5x5 零均值等向 DoG, 4 LB, 0-mul, L1=32, base_sh8=2)
  - wide_dog5x5    (5x5 寬頻等向 DoG, 4 LB, 0-mul, L1=64, base_sh8=3)
  - box2_saddle3   (2602 對照基準, 3 LB, 0-mul, L1=16, base_sh8=1)

戰場 A (方波與直線性, parabolic_2d_clz_s9, 4b >> base_sh8+4):
  - 13_NG, 14_NG, 15_NG (@Certain Angle), 16_NG (@Certain Angle)
  - 指標: d_x/d_y 等向比, |a5|/sqrt(d_x*d_y) 交叉耦合, perp_RMSE, perp_ptp, rev_glitch, Overflow

戰場 B (玻璃 ToG 軌跡精度, Offline CSBC 8b>>base_sh8 與 Online Cold K=2 4b>>base_sh8+3):
  - Clean_1.0ips, Clean_0.1ips-2, 0.1in_0.005ips, Dirty_0.1ips, Leo 1ips / 2ips / 4ips
  - 指標: E_close, Global_RMSE, RadRMSE, AspectRatio, CoastPct, Overflow
"""

import csv
import os
import shutil
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

plt.rcParams["font.sans-serif"] = ["Microsoft JhengHei", "SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from step1_anchor_and_textureless_analyzer import OpniRawIO
from run_normal_mode import crop_roi, compute_circle_and_global_rmse
from fixed_point_core import FixedPointTracker

OUT_DIR = os.path.join(ROOT, "ablation_output", "v3_filter_ablation")
REP_DIR = os.path.join(ROOT, "reports", "v3_filter_latest")

FILTERS = [
    {"id": "01_bp3x7",     "type": "bandpass3x7",    "label": "bp3x7 (2LB)",     "base_sh8": 5, "lb": 2, "taps": 21, "bw": "S20"},
    {"id": "02_bp3x7_r0",  "type": "bandpass3x7_r0", "label": "bp3x7_r0 (2LB)",  "base_sh8": 4, "lb": 2, "taps": 18, "bw": "S20"},
    {"id": "03_box2_lap4", "type": "box2_lap4",      "label": "box2_lap4 (3LB)", "base_sh8": 1, "lb": 3, "taps": 12, "bw": "S16"},
    {"id": "04_box2_lap8", "type": "box2_lap8",      "label": "box2_lap8 (3LB)", "base_sh8": 2, "lb": 3, "taps": 16, "bw": "S18"},
    {"id": "05_dog5x5_zn", "type": "dog5x5_zn",      "label": "dog5x5_zn (4LB)", "base_sh8": 2, "lb": 4, "taps": 21, "bw": "S18"},
    {"id": "06_wide_dog5", "type": "wide_dog5x5",    "label": "wide_dog5 (4LB)", "base_sh8": 3, "lb": 4, "taps": 25, "bw": "S18"},
    {"id": "07_b2s3",      "type": "box2_saddle3",   "label": "b2s3 (3LB ctrl)", "base_sh8": 1, "lb": 3, "taps": 16, "bw": "S16"},
]

MP_DATASETS = [
    {"key": "13_NG", "path": r"C:\Data\鋸齒不對稱\13_鋸齒不對稱(白鼠墊NG).raw", "seg": None},
    {"key": "14_NG", "path": r"C:\Data\鋸齒不對稱\14_鋸齒不對稱(白鼠墊NG).raw", "seg": None},
    {"key": "15_NG", "path": r"C:\Data\鋸齒不對稱\15_鋸齒不對稱(白鼠墊NG @Certain Angle with #10).raw", "seg": (10000, 20000)},
    {"key": "16_NG", "path": r"C:\Data\鋸齒不對稱\16_鋸齒不對稱(白鼠墊NG @Certain Angle with #10).raw", "seg": None},
]

GLASS_DATASETS = [
    {"key": "Clean_1ips",   "path": r"C:\Data\testPattern玻璃\20260529\Circle\Clean Glass\Radius 0.5 inch\P3950_Circle_0.5inch_1rev_1ips\Image\P3950_Circle_0.5inch_1rev_1ips-1.raw"},
    {"key": "Clean_0.1ips", "path": r"C:\Data\testPattern玻璃\20260529\Circle\Clean Glass\Radius 0.5 inch\P3950_Circle_0.5inch_1rev_0.1ips\Image\P3950_Circle_0.5inch_1rev_0.1ips-2.raw"},
    {"key": "Glass_0.005ips","path": r"C:\Data\testPattern玻璃\Circle_R0.1inch_IPS0.005_Glass\POS1-1.raw"},
    {"key": "Dirty_0.1ips", "path": r"C:\Data\testPattern玻璃\20260529\Circle\Dirty Glass\Radius 0.5 inch\P3950_Circle_0.5inch_1rev_0.1ips\Image\P3950_Circle_0.5inch_1rev_0.1ips-1.raw"},
    {"key": "Leo_1ips",     "path": r"C:\Data\DATA_FAMS\FAMS_GLASS\FAMS_Glass_Circle_1.0inch_1ips.raw"},
    {"key": "Leo_2ips",     "path": r"C:\Data\DATA_FAMS\FAMS_GLASS\FAMS_Glass_Circle_1.0inch_2ips.raw"},
    {"key": "Leo_4ips",     "path": r"C:\Data\DATA_FAMS\FAMS_GLASS\FAMS_Glass_Circle_1.0inch_4ips.raw"},
]


def find_best_straight_seg(xy, fixed_seg=None):
    n = len(xy)
    if fixed_seg is not None:
        return fixed_seg[0], min(fixed_seg[1], n)
    best_r2, best_s, best_e = 1e9, int(n * 0.1), min(n, int(n * 0.1) + 5000)
    for s in range(0, max(1, n - 5000), 2000):
        e = s + 5000
        sub = xy[s:e]
        if np.hypot(sub[-1, 0] - sub[0, 0], sub[-1, 1] - sub[0, 1]) < 10.0:
            continue
        p = sub - np.mean(sub, axis=0)
        vals, _ = np.linalg.eigh(np.cov(p.T))
        rmse = float(np.sqrt(max(0.0, vals[0])))
        if rmse < best_r2:
            best_r2, best_s, best_e = rmse, s, e
    return best_s, best_e


def compute_perp_residual(xy, s0, s1):
    sub = xy[s0:s1].astype(np.float64)
    pts = sub - np.mean(sub, axis=0)
    _, eigvecs = np.linalg.eigh(np.cov(pts.T))
    normal = eigvecs[:, 0]
    if normal[1] < 0:
        normal = -normal
    perp = pts @ normal
    return float(np.sqrt(np.mean(perp ** 2))), float(np.ptp(perp))


def sample_curvature_isotropy(raw_path, flt_cfg, feat_shift, sample_step=20, max_samples=400):
    """Estimate mean curvature isotropy |d_x/d_y| and |a5|/sqrt(d_x*d_y) on integer-centered 3x3 patches."""
    hdr = OpniRawIO.read_header(raw_path)
    w, h = hdr["width"], hdr["height"]
    roi = (12, 12, 40, 40) if (w == 64 and h == 64) else None
    roi_shape = (40, 40) if roi is not None else (h, w)
    tr = FixedPointTracker(
        search_radius=1, use_corner_filter=False, use_bandpass_filter=True,
        bandpass_type=flt_cfg["type"], feature_bits=4, feature_shift=feat_shift,
        subpixel_mode="parabolic_2d_clz_s9", coast_sharp_thd_q8=0,
        online_csbc_mode="off", surface_mode="manual",
        raw_bits=hdr["bit_depth"], roi_shape=roi_shape,
    )
    dxdy_list = []
    cross_list = []
    with open(raw_path, "rb") as f:
        prev_feat = None
        cnt = 0
        for i in range(0, hdr["num_frames"], sample_step):
            fr = crop_roi(OpniRawIO.load_frame(f, hdr, i), roi)
            if fr is None:
                break
            cur = tr.preprocess_frame_int(fr)
            if prev_feat is not None:
                z = np.zeros((3, 3), dtype=np.float64)
                for dy in (-1, 0, 1):
                    for dx in (-1, 0, 1):
                        z[dy + 1, dx + 1] = float(tr.eval_cov_fixed_q8(prev_feat, cur, dx, dy, apply_csbc=False))
                c = z[1, 1]
                ddx = 2.0 * c - z[1, 0] - z[1, 2]
                ddy = 2.0 * c - z[0, 1] - z[2, 1]
                a5 = 0.25 * (z[2, 2] + z[0, 0] - z[2, 0] - z[0, 2])
                if ddx > 10.0 and ddy > 10.0:
                    dxdy_list.append(ddx / ddy)
                    cross_list.append(abs(a5) / np.sqrt(ddx * ddy))
                    cnt += 1
                    if cnt >= max_samples:
                        break
            prev_feat = cur
    return (
        float(np.median(dxdy_list)) if dxdy_list else float("nan"),
        float(np.median(cross_list)) if cross_list else float("nan"),
    )


def run_mp_job(ds, flt):
    t0 = time.perf_counter()
    raw_path = ds["path"]
    hdr = OpniRawIO.read_header(raw_path)
    w, h = hdr["width"], hdr["height"]
    roi = (12, 12, 40, 40) if (w == 64 and h == 64) else None
    roi_shape = (40, 40) if roi is not None else (h, w)
    n_frames = hdr["num_frames"]
    fshift = flt["base_sh8"] + 4

    tr = FixedPointTracker(
        search_radius=1, subpixel_scale=32, keyframe_dist=2.5, squal_th=5.0,
        use_corner_filter=False, use_bandpass_filter=True,
        bandpass_type=flt["type"], feature_bits=4, feature_shift=fshift,
        subpixel_mode="parabolic_2d_clz_s9",
        max_phys_v=4.0, max_accel=4.0, coast_decay_interval=0,
        coast_sharp_thd_q8=0, coast_exit_cnt=1,
        static_bias_table_q8=None, ae_scalar_mode="none",
        online_csbc_mode="off", surface_mode="manual",
        raw_bits=hdr["bit_depth"], roi_shape=roi_shape,
    )
    xy = np.zeros((n_frames, 2), dtype=np.float64)
    with open(raw_path, "rb") as f:
        for i in range(n_frames):
            fr = crop_roi(OpniRawIO.load_frame(f, hdr, i), roi)
            if fr is None:
                n_frames = i
                break
            r = tr.step(fr, i)
            xy[i, 0], xy[i, 1] = r["est_x"], r["est_y"]
    xy = xy[:n_frames]
    fp = tr.get_fixed_point_stats()
    bw = tr.get_bitwidth_report()
    s0, s1 = find_best_straight_seg(xy, ds["seg"])
    p_rmse, p_ptp = compute_perp_residual(xy, s0, s1)
    dx_dy, cross_r = sample_curvature_isotropy(raw_path, flt, fshift)
    return {
        "battle": "MP",
        "dataset": ds["key"],
        "filter": flt["type"],
        "label": flt["label"],
        "mode": f"4b>>{fshift}",
        "overflow": int(fp["overflow_count"]) + int(bw["total_ovf_count"]),
        "dx_dy": dx_dy,
        "cross_ratio": cross_r,
        "perp_rmse": p_rmse,
        "perp_ptp": p_ptp,
        "rev_glitch": int(fp["reversal_glitches_before"]),
        "fb1d": int(fp["subpel_fallback_1d_count"]),
        "sat_pct": float(fp["feature_sat_rate_pct"]),
        "elapsed_s": round(time.perf_counter() - t0, 2),
    }


def run_glass_job(ds, flt, csbc_mode):
    t0 = time.perf_counter()
    raw_path = ds["path"]
    hdr = OpniRawIO.read_header(raw_path)
    w, h = hdr["width"], hdr["height"]
    roi = (12, 12, 40, 40) if (w == 64 and h == 64) else None
    roi_shape = (40, 40) if roi is not None else (h, w)
    n_frames = hdr["num_frames"]

    if csbc_mode == "offline_8b":
        fbits, fshift = 8, flt["base_sh8"]
        proto = FixedPointTracker(
            search_radius=1, use_corner_filter=False, use_bandpass_filter=True,
            bandpass_type=flt["type"], feature_bits=fbits, feature_shift=fshift,
            raw_bits=hdr["bit_depth"], roi_shape=roi_shape,
        )
        with open(raw_path, "rb") as fc:
            bs_tbl, bg_cal = FixedPointTracker.calibrate_csbc_table_fixed(
                lambda idx: crop_roi(OpniRawIO.load_frame(fc, hdr, idx), roi),
                n_frames, proto.preprocess_frame_int, max_lag=4, return_bg_cal=True,
            )
        on_mode, scan_lags = "off", 0
    else:
        fbits, fshift = 4, flt["base_sh8"] + 3
        bs_tbl = np.zeros((9, 9), dtype=np.int32)
        bg_cal = 0
        on_mode, scan_lags = "cold", 2

    tr = FixedPointTracker(
        search_radius=1, subpixel_scale=32, keyframe_dist=2.5, squal_th=5.0,
        use_corner_filter=False, use_bandpass_filter=True,
        bandpass_type=flt["type"], feature_bits=fbits, feature_shift=fshift,
        subpixel_mode="parabolic_2d_clz_s9",
        max_phys_v=4.0, max_accel=4.0, coast_decay_interval=0,
        coast_sharp_thd_q8=128, coast_exit_cnt=1,
        static_bias_table_q8=bs_tbl, ae_scalar_mode="raw_sum",
        bg_cal_level=bg_cal, online_csbc_mode=on_mode, csbc_scan_lags_per_frame=scan_lags,
        surface_mode="manual", raw_bits=hdr["bit_depth"], roi_shape=roi_shape,
    )
    xy = np.zeros((n_frames, 2), dtype=np.float64)
    with open(raw_path, "rb") as f:
        for i in range(n_frames):
            fr = crop_roi(OpniRawIO.load_frame(f, hdr, i), roi)
            if fr is None:
                n_frames = i
                break
            r = tr.step(fr, i)
            xy[i, 0], xy[i, 1] = r["est_x"], r["est_y"]
    xy = xy[:n_frames]
    fp = tr.get_fixed_point_stats()
    bw = tr.get_bitwidth_report()
    ovf = int(fp["overflow_count"]) + int(bw["total_ovf_count"])
    e_close = float(np.hypot(xy[-1, 0] - xy[0, 0], xy[-1, 1] - xy[0, 1]))
    _, _, _, r_rmse, ar, g_rmse, _ = compute_circle_and_global_rmse(xy[:, 0], xy[:, 1], raw_path)
    coast_pct = 100.0 * float(tr.stats["coast_frames"]) / max(1, n_frames)
    return {
        "battle": "GLASS",
        "dataset": ds["key"],
        "filter": flt["type"],
        "label": flt["label"],
        "mode": csbc_mode,
        "overflow": ovf,
        "e_close": e_close,
        "global_rmse": g_rmse,
        "rad_rmse": r_rmse,
        "aspect_ratio": ar,
        "coast_pct": coast_pct,
        "sat_pct": float(fp["feature_sat_rate_pct"]),
        "elapsed_s": round(time.perf_counter() - t0, 2),
    }


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    os.makedirs(REP_DIR, exist_ok=True)

    active_mp = [d for d in MP_DATASETS if os.path.exists(d["path"])]
    active_gl = [d for d in GLASS_DATASETS if os.path.exists(d["path"])]
    print(f"Running v3 dual-battlefield ablation: MP({len(active_mp)}x{len(FILTERS)}) + Glass({len(active_gl)}x{len(FILTERS)}x2)...")

    mp_order = {d["key"]: i for i, d in enumerate(MP_DATASETS)}
    gl_order = {d["key"]: i for i, d in enumerate(GLASS_DATASETS)}
    flt_order = {f["type"]: i for i, f in enumerate(FILTERS)}

    mp_rows = []
    glass_rows = []
    with ProcessPoolExecutor(max_workers=10) as ex:
        mp_futs = [ex.submit(run_mp_job, ds, flt) for ds in active_mp for flt in FILTERS]
        for fut in as_completed(mp_futs):
            row = fut.result()
            mp_rows.append(row)
            print(f"  [MP   {row['dataset']:6s}] {row['filter']:15s} | ovf={row['overflow']} | dx/dy={row['dx_dy']:.3f} | cross={row['cross_ratio']:.3f} | perp={row['perp_rmse']:.4f} | rev={row['rev_glitch']:6d} ({row['elapsed_s']}s)")

        mp_rows.sort(key=lambda r: (mp_order[r["dataset"]], flt_order[r["filter"]]))
        with open(os.path.join(OUT_DIR, "mp_summary.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(mp_rows[0].keys()))
            w.writeheader()
            w.writerows(mp_rows)

        gl_futs = [
            ex.submit(run_glass_job, ds, flt, m)
            for m in ("offline_8b", "cold_k2_4b")
            for ds in active_gl
            for flt in FILTERS
        ]
        for fut in as_completed(gl_futs):
            row = fut.result()
            glass_rows.append(row)
            print(f"  [{row['mode']:10s} {row['dataset']:13s}] {row['filter']:15s} | ovf={row['overflow']} | E_close={row['e_close']:7.2f} | GRMSE={row['global_rmse']:6.2f} | Rad={row['rad_rmse']:6.2f} | Coast={row['coast_pct']:5.1f}% ({row['elapsed_s']}s)")

    glass_rows.sort(key=lambda r: (r["mode"], gl_order[r["dataset"]], flt_order[r["filter"]]))
    with open(os.path.join(OUT_DIR, "glass_summary.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(glass_rows[0].keys()))
        w.writeheader()
        w.writerows(glass_rows)

    # Chart 1: Square-wave Straightness & Anisotropy
    fig, axes = plt.subplots(1, 3, figsize=(16, 5))
    x = np.arange(len(FILTERS))
    for ds_k in [d["key"] for d in active_mp]:
        sub = [r for r in mp_rows if r["dataset"] == ds_k]
        axes[0].plot(x, [r["dx_dy"] for r in sub], marker="o", label=ds_k)
        axes[1].plot(x, [r["perp_rmse"] for r in sub], marker="s", label=ds_k)
        axes[2].plot(x, [r["rev_glitch"] for r in sub], marker="^", label=ds_k)
    axes[0].axhline(1.0, color="gray", linestyle="--", linewidth=1)
    axes[0].set_title("Curvature Isotropy |d_x / d_y| (Ideal=1.0)")
    axes[1].set_title("Straightness perp_RMSE (px, Lower Better)")
    axes[2].set_title("Subpel Reversal Glitch (Lower Better)")
    for ax in axes:
        ax.set_xticks(x)
        ax.set_xticklabels([f["type"] for f in FILTERS], rotation=28, ha="right", fontsize=8)
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=8)
    plt.tight_layout()
    plt.savefig(os.path.join(OUT_DIR, "v3_mp_straightness.png"), dpi=150)
    plt.close()

    # Chart 2: ToG Glass Cold K=2 vs Offline CSBC Mean RadRMSE
    fig, axes = plt.subplots(1, 2, figsize=(15, 5.5))
    for ax, mode_k, title in zip(axes, ("offline_8b", "cold_k2_4b"), ("Offline CSBC (8-bit)", "Online Cold K=2 (4-bit)")):
        for ds_k in [d["key"] for d in active_gl]:
            sub = [r for r in glass_rows if r["mode"] == mode_k and r["dataset"] == ds_k]
            ax.plot(x, [r["rad_rmse"] for r in sub], marker="o", label=ds_k)
        ax.set_title(f"ToG Glass RadRMSE (px) — {title}")
        ax.set_xticks(x)
        ax.set_xticklabels([f["type"] for f in FILTERS], rotation=28, ha="right", fontsize=8)
        ax.set_yscale("log")
        ax.grid(True, which="both", alpha=0.3)
        ax.legend(fontsize=8, ncol=2)
    plt.tight_layout()
    plt.savefig(os.path.join(OUT_DIR, "v3_tog_glass_comparison.png"), dpi=150)
    plt.close()

    for fn in ("mp_summary.csv", "glass_summary.csv", "v3_mp_straightness.png", "v3_tog_glass_comparison.png"):
        shutil.copy2(os.path.join(OUT_DIR, fn), os.path.join(REP_DIR, fn))

    ovf_tot = sum(r["overflow"] for r in mp_rows) + sum(r["overflow"] for r in glass_rows)
    print(f"\nDONE! Total runs={len(mp_rows)+len(glass_rows)}, Total Overflow={ovf_tot}. Outputs copied to {REP_DIR}")


if __name__ == "__main__":
    main()
