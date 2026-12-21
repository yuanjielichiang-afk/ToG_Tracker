"""
========================================================================================
v4 Ablation Study: CSBC Anchor 縮減 / 共用 ref_feat 生命週期 vs 非 CSBC 無 Flash FPN 方案
========================================================================================
實驗一（6 組真實玻璃資料集 × 8 種 0-Flash 線上 FPN 抑制方案，bandpass3x7 + CLZ S9）：
  1. offline_csbc_8b   (8b>>5 離線校準天花板, 123B B_S)
  2. none_0B           (4b>>8 無 FPN 扣除, 0B)
  3. spatial_dz1_0B    (4b>>8 |feat|<=1 空間死區 coring, 0B)
  4. spatial_dz2_0B    (4b>>8 |feat|<=2 空間死區 coring, 0B)
  5. online_feat_iir   (4b>>8 影像域逐像素 Q.4 FPN IIR, 1,020~1,292B SRAM)
  6. csbc_full_cold_k2 (4b>>8 cold K=2 完整 Anchor, 123B + 510~648B)
  7. csbc_mini_cold_k2 (4b>>8 mini_anchor_cold K=2 Stride-2 Anchor, 123B + 128~162B)
  8. csbc_lifecycle_0a (4b>>8 lifecycle_0a K=2 共用 ref_feat, 123B + 0B Anchor)

實驗二（Clean_1ips 兩圈 4,694 幀動態擾動與自癒驗證）：
  - Case A (Lens Dust + Lift->Land @ f=2347): 第 2 圈起注入 +18 DN 靜態鏡片微塵斑並觸發抬起落地
  - Case B (No-Lift FPN 0.6x Drop @ f=2347): 不抬鼠下突降鏡頭對比至 0.6x，觸發 lifecycle_0a 16 幀高估自癒

輸出至 reports/v4_csbc_fpn_latest/ 與 ablation_output/v4_csbc_fpn/。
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

OUT_DIR = os.path.join(ROOT, "ablation_output", "v4_csbc_fpn")
REP_DIR = os.path.join(ROOT, "reports", "v4_csbc_fpn_latest")

DATASETS = [
    {"key": "Clean_1ips",     "path": r"C:\Data\testPattern玻璃\20260529\Circle\Clean Glass\Radius 0.5 inch\P3950_Circle_0.5inch_1rev_1ips\Image\P3950_Circle_0.5inch_1rev_1ips-1.raw"},
    {"key": "Clean_0.1ips",   "path": r"C:\Data\testPattern玻璃\20260529\Circle\Clean Glass\Radius 0.5 inch\P3950_Circle_0.5inch_1rev_0.1ips\Image\P3950_Circle_0.5inch_1rev_0.1ips-2.raw"},
    {"key": "Glass_0.005ips", "path": r"C:\Data\testPattern玻璃\Circle_R0.1inch_IPS0.005_Glass\POS1-1.raw"},
    {"key": "Dirty_0.1ips",   "path": r"C:\Data\testPattern玻璃\20260529\Circle\Dirty Glass\Radius 0.5 inch\P3950_Circle_0.5inch_1rev_0.1ips\Image\P3950_Circle_0.5inch_1rev_0.1ips-1.raw"},
    {"key": "Leo_1ips",       "path": r"C:\Data\DATA_FAMS\FAMS_GLASS\FAMS_Glass_Circle_1.0inch_1ips.raw"},
    {"key": "Leo_4ips",       "path": r"C:\Data\DATA_FAMS\FAMS_GLASS\FAMS_Glass_Circle_1.0inch_4ips.raw"},
]

METHODS = [
    {"id": "01_offline_csbc_8b",   "label": "Offline CSBC (8b)",   "fb": 8, "fs": 5, "fpn": "csbc", "online": "off",              "k": 0, "extra": "off",             "sram_desc": "123B (PC預校)"},
    {"id": "02_none_0B",           "label": "No FPN (0B)",         "fb": 4, "fs": 8, "fpn": "none", "online": "off",              "k": 0, "extra": "off",             "sram_desc": "0B"},
    {"id": "03_spatial_dz1_0B",    "label": "Spatial DZ<=1 (0B)",  "fb": 4, "fs": 8, "fpn": "none", "online": "off",              "k": 0, "extra": "spatial_dz1",     "sram_desc": "0B"},
    {"id": "04_spatial_dz2_0B",    "label": "Spatial DZ<=2 (0B)",  "fb": 4, "fs": 8, "fpn": "none", "online": "off",              "k": 0, "extra": "spatial_dz2",     "sram_desc": "0B"},
    {"id": "05_online_feat_iir",   "label": "Online Feat IIR",     "fb": 4, "fs": 8, "fpn": "none", "online": "off",              "k": 0, "extra": "online_feat_iir", "sram_desc": "1,020~1,292B (Q.4 map)"},
    {"id": "06_csbc_full_cold_k2", "label": "Full Anchor cold K2", "fb": 4, "fs": 8, "fpn": "csbc", "online": "cold",             "k": 2, "extra": "off",             "sram_desc": "123B + 510~648B"},
    {"id": "07_csbc_mini_cold_k2", "label": "Mini Anchor cold K2", "fb": 4, "fs": 8, "fpn": "csbc", "online": "mini_anchor_cold", "k": 2, "extra": "off",             "sram_desc": "123B + 128~162B"},
    {"id": "08_csbc_lifecycle_0a", "label": "Lifecycle 0A K2",     "fb": 4, "fs": 8, "fpn": "csbc", "online": "lifecycle_0a",     "k": 2, "extra": "off",             "sram_desc": "123B + 0B Anchor"},
]


def run_exp1_job(ds, m):
    t0 = time.perf_counter()
    raw_path = ds["path"]
    hdr = OpniRawIO.read_header(raw_path)
    w, h = hdr["width"], hdr["height"]
    roi = (12, 12, 40, 40) if (w == 64 and h == 64) else None
    roi_shape = (40, 40) if roi is not None else (h, w)
    n_frames = hdr["num_frames"]

    bs_tbl = None
    bg_cal = 0
    if m["fpn"] == "csbc" and m["online"] == "off":
        proto = FixedPointTracker(
            search_radius=1, use_corner_filter=False, use_bandpass_filter=True,
            bandpass_type="bandpass3x7", feature_bits=m["fb"], feature_shift=m["fs"],
            raw_bits=hdr["bit_depth"], roi_shape=roi_shape,
        )
        with open(raw_path, "rb") as fc:
            bs_tbl, bg_cal = FixedPointTracker.calibrate_csbc_table_fixed(
                lambda idx: crop_roi(OpniRawIO.load_frame(fc, hdr, idx), roi),
                n_frames, proto.preprocess_frame_int, max_lag=4, return_bg_cal=True,
            )

    tr = FixedPointTracker(
        search_radius=1, subpixel_scale=32, keyframe_dist=2.5, squal_th=5.0,
        use_corner_filter=False, use_bandpass_filter=True,
        bandpass_type="bandpass3x7", feature_bits=m["fb"], feature_shift=m["fs"],
        subpixel_mode="parabolic_2d_clz_s9",
        max_phys_v=4.0, max_accel=4.0, coast_decay_interval=0,
        coast_sharp_thd_q8=128 if m["fpn"] == "csbc" else 0,
        coast_exit_cnt=1,
        static_bias_table_q8=bs_tbl, ae_scalar_mode="raw_sum" if m["fpn"] == "csbc" else "none",
        bg_cal_level=bg_cal if bg_cal > 0 else None,
        online_csbc_mode=m["online"], csbc_scan_lags_per_frame=m["k"],
        fpn_extra_mode=m["extra"], surface_mode="manual",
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
    ovf = int(fp["overflow_count"]) + int(bw["total_ovf_count"])
    e_close = float(np.hypot(xy[-1, 0] - xy[0, 0], xy[-1, 1] - xy[0, 1]))
    _, _, _, r_rmse, ar, g_rmse, _ = compute_circle_and_global_rmse(xy[:, 0], xy[:, 1], raw_path)
    coast_pct = 100.0 * float(tr.stats["coast_frames"]) / max(1, n_frames)
    wf, hf = roi_shape[1] - 6, roi_shape[0] - 2
    anchor_bytes = 0
    if m["online"] in ("cold", "adapt"):
        anchor_bytes = (wf * hf + 1) // 2
    elif m["online"] == "mini_anchor_cold":
        mw, mh = (wf + 1) // 2, (hf + 1) // 2
        anchor_bytes = (mw * mh + 1) // 2
    elif m["extra"] == "online_feat_iir":
        anchor_bytes = wf * hf * 1
    bs_bytes = 123 if m["fpn"] == "csbc" else 0

    return {
        "dataset": ds["key"],
        "method": m["id"],
        "label": m["label"],
        "overflow": ovf,
        "fpn_anchor_bytes": bs_bytes + anchor_bytes,
        "e_close": e_close,
        "global_rmse": g_rmse,
        "rad_rmse": r_rmse,
        "aspect_ratio": ar,
        "coast_pct": coast_pct,
        "warmup_frame": int(fp["csbc_warmup_done_frame"]),
        "csbc_upd": int(fp["csbc_updates"]),
        "max_evals": int(tr.max_corr_evals_per_frame),
        "elapsed_s": round(time.perf_counter() - t0, 2),
    }


def run_exp2_dynamic_recovery(clean_path):
    """Experiment 2: Dynamic Lens-Dust + Lift->Land (Case A) and No-Lift 0.6x FPN Drop (Case B)."""
    hdr = OpniRawIO.read_header(clean_path)
    n_one = hdr["num_frames"]
    with open(clean_path, "rb") as f:
        lap_frames = [OpniRawIO.load_frame(f, hdr, i).astype(np.int32) for i in range(n_one)]

    # Prepare synthetic dust spot (height/width = 36x36)
    h, w = lap_frames[0].shape
    yy, xx = np.mgrid[0:h, 0:w]
    dust_spot = np.round(18.0 * np.exp(-(((yy - 14.0) ** 2 + (xx - 19.0) ** 2) / 4.5))).astype(np.int32)

    # Calibrate offline B_S from clean lap 1
    proto = FixedPointTracker(
        search_radius=1, use_corner_filter=False, use_bandpass_filter=True,
        bandpass_type="bandpass3x7", feature_bits=4, feature_shift=8,
        raw_bits=hdr["bit_depth"], roi_shape=(h, w),
    )
    bs_off, bg_off = FixedPointTracker.calibrate_csbc_table_fixed(
        lambda i: lap_frames[i], n_one, proto.preprocess_frame_int, max_lag=4, return_bg_cal=True
    )

    cases = [
        ("CaseA_Dust_LiftLand", "offline_csbc",     4, 8, "csbc", "off",              0, "off",             True,  "dust"),
        ("CaseA_Dust_LiftLand", "zero_anchor_cold", 4, 8, "csbc", "zero_anchor_cold", 2, "off",             True,  "dust"),
        ("CaseA_Dust_LiftLand", "mini_anchor_cold", 4, 8, "csbc", "mini_anchor_cold", 2, "off",             True,  "dust"),
        ("CaseA_Dust_LiftLand", "lifecycle_0a",     4, 8, "csbc", "lifecycle_0a",     2, "off",             True,  "dust"),
        ("CaseB_NoLift_0.6xFPN", "offline_csbc",    4, 8, "csbc", "off",              0, "off",             False, "drop06"),
        ("CaseB_NoLift_0.6xFPN", "zero_anchor_cold",4, 8, "csbc", "zero_anchor_cold", 2, "off",             False, "drop06"),
        ("CaseB_NoLift_0.6xFPN", "lifecycle_0a",    4, 8, "csbc", "lifecycle_0a",     2, "off",             False, "drop06"),
    ]

    results = []
    traj_plot = {}
    for case_name, mname, fb, fs, fpn, onm, k, ext, do_lift, pert in cases:
        tr = FixedPointTracker(
            search_radius=1, subpixel_scale=32, keyframe_dist=2.5, squal_th=5.0,
            use_corner_filter=False, use_bandpass_filter=True,
            bandpass_type="bandpass3x7", feature_bits=fb, feature_shift=fs,
            subpixel_mode="parabolic_2d_clz_s9",
            max_phys_v=4.0, max_accel=4.0, coast_sharp_thd_q8=128, coast_exit_cnt=1,
            static_bias_table_q8=bs_off if onm == "off" else None,
            ae_scalar_mode="raw_sum", bg_cal_level=bg_off if onm == "off" else None,
            online_csbc_mode=onm, csbc_scan_lags_per_frame=k, fpn_extra_mode=ext,
            surface_mode="manual", raw_bits=hdr["bit_depth"], roi_shape=(h, w),
        )
        n_tot = 2 * n_one
        xy = np.zeros((n_tot, 2), dtype=np.float64)
        for i in range(n_tot):
            fr = lap_frames[i % n_one]
            if i >= n_one:
                if pert == "dust":
                    fr = np.clip(fr + dust_spot, 0, 255)
                elif pert == "drop06":
                    mu = int(np.mean(fr))
                    fr = np.clip(mu + np.round(0.60 * (fr - mu)).astype(np.int32), 0, 255)
            if do_lift and i == n_one:
                tr.on_lift_land()
            r = tr.step(fr, i)
            xy[i, 0], xy[i, 1] = r["est_x"], r["est_y"]

        # Lap 2 relative trajectory metrics
        xy2 = xy[n_one:] - xy[n_one]
        fp = tr.get_fixed_point_stats()
        bw = tr.get_bitwidth_report()
        ovf = int(fp["overflow_count"]) + int(bw["total_ovf_count"])
        e_close2 = float(np.hypot(xy2[-1, 0] - xy2[0, 0], xy2[-1, 1] - xy2[0, 1]))
        _, _, _, r_rmse2, ar2, g_rmse2, _ = compute_circle_and_global_rmse(xy2[:, 0], xy2[:, 1], clean_path)
        traj_plot[(case_name, mname)] = xy2
        results.append({
            "case": case_name,
            "method": mname,
            "overflow": ovf,
            "lap2_e_close": round(e_close2, 2),
            "lap2_global_rmse": round(g_rmse2, 2),
            "lap2_rad_rmse": round(r_rmse2, 2),
            "lap2_aspect": round(ar2, 3),
            "csbc_upd": int(fp["csbc_updates"]),
            "tl_upd": int(fp["tl_csbc_updates"]),
            "total_coast": int(tr.stats["coast_frames"]),
        })
        print(f"  [EXP2 {case_name:21s}] {mname:16s} | ovf={ovf} | Lap2_Ec={e_close2:6.2f} | Lap2_Glb={g_rmse2:6.2f} | Lap2_Rad={r_rmse2:6.2f} | upd={fp['csbc_updates']} (tl={fp['tl_csbc_updates']})")
    return results, traj_plot


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    os.makedirs(REP_DIR, exist_ok=True)
    active_ds = [d for d in DATASETS if os.path.exists(d["path"])]
    print(f"Running v4 Exp 1: {len(active_ds)} datasets x {len(METHODS)} methods = {len(active_ds)*len(METHODS)} runs...")

    rows = []
    with ProcessPoolExecutor(max_workers=10) as ex:
        futs = [ex.submit(run_exp1_job, ds, m) for ds in active_ds for m in METHODS]
        for fut in as_completed(futs):
            r = fut.result()
            rows.append(r)
            print(f"  [{r['dataset']:14s}] {r['method']:21s} | ovf={r['overflow']} | SRAM={r['fpn_anchor_bytes']:4d}B | E_close={r['e_close']:7.2f} | GRMSE={r['global_rmse']:7.2f} | Rad={r['rad_rmse']:6.2f} | Coast={r['coast_pct']:5.1f}% | warm={r['warmup_frame']}")

    ds_ord = {d["key"]: i for i, d in enumerate(DATASETS)}
    m_ord = {m["id"]: i for i, m in enumerate(METHODS)}
    rows.sort(key=lambda r: (ds_ord[r["dataset"]], m_ord[r["method"]]))

    with open(os.path.join(OUT_DIR, "exp1_fpn_summary.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    print("\nRunning v4 Exp 2 (Dynamic Dust + Lift-Land & No-Lift 0.6x Drop)...")
    exp2_rows, traj_plot = run_exp2_dynamic_recovery(active_ds[0]["path"])
    with open(os.path.join(OUT_DIR, "exp2_lifecycle_recovery.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(exp2_rows[0].keys()))
        w.writeheader()
        w.writerows(exp2_rows)

    # Chart 1: Exp 1 FPN methods comparison
    fig, axes = plt.subplots(1, 2, figsize=(16, 5.5))
    x = np.arange(len(METHODS))
    for ds_k in [d["key"] for d in active_ds]:
        sub = [r for r in rows if r["dataset"] == ds_k]
        axes[0].plot(x, [max(0.5, r["rad_rmse"]) for r in sub], marker="o", label=ds_k)
    axes[0].set_title("RadRMSE Across 6 Glass Datasets (Log Scale, Lower Better)")
    axes[0].set_yscale("log")
    axes[0].set_xticks(x)
    axes[0].set_xticklabels([m["label"] for m in METHODS], rotation=28, ha="right", fontsize=8)
    axes[0].grid(True, which="both", alpha=0.3)
    axes[0].legend(fontsize=8)

    # SRAM vs Mean RadRMSE (Clean_1ips..Dirty_0.1ips + Leo_1ips + Leo_4ips finite tracking)
    srams = [np.mean([r["fpn_anchor_bytes"] for r in rows if r["method"] == m["id"]]) for m in METHODS]
    mean_rad = [np.median([r["rad_rmse"] for r in rows if r["method"] == m["id"] and r["rad_rmse"] > 0.01]) for m in METHODS]
    axes[1].scatter(srams, mean_rad, s=110, c=["#1d4ed8", "#9ca3af", "#d97706", "#b45309", "#dc2626", "#2563eb", "#059669", "#7c3aed"])
    for sx, ry, m in zip(srams, mean_rad, METHODS):
        axes[1].annotate(m["label"], (sx, ry), textcoords="offset points", xytext=(6, 4), fontsize=8)
    axes[1].set_title("FPN+Anchor SRAM (Bytes) vs Median RadRMSE (Lower-Left Better)")
    axes[1].set_xlabel("FPN + Anchor SRAM (Bytes, 0 Flash RAM)")
    axes[1].set_ylabel("Median RadRMSE (px)")
    axes[1].set_yscale("log")
    axes[1].grid(True, which="both", alpha=0.3)
    plt.tight_layout()
    plt.savefig(os.path.join(OUT_DIR, "v4_fpn_methods_comparison.png"), dpi=150)
    plt.close()

    # Chart 2: Exp 2 Lap 2 trajectory recovery
    fig, axes = plt.subplots(1, 2, figsize=(13, 5.5))
    colors = {"offline_csbc": "#dc2626", "zero_anchor_cold": "#d97706", "mini_anchor_cold": "#2563eb", "lifecycle_0a": "#059669"}
    for ax, cname, title in zip(
        axes,
        ("CaseA_Dust_LiftLand", "CaseB_NoLift_0.6xFPN"),
        ("Case A: Lap2 After +18DN Dust Spot + Lift-Land", "Case B: Lap2 After No-Lift 0.6x FPN Contrast Drop"),
    ):
        for (ck, mk), xy2 in traj_plot.items():
            if ck == cname:
                ax.plot(xy2[:, 0], xy2[:, 1], label=mk, color=colors.get(mk, None), linewidth=1.3)
        ax.set_title(title)
        ax.set_aspect("equal", "box")
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=9)
    plt.tight_layout()
    plt.savefig(os.path.join(OUT_DIR, "v4_lifecycle_recovery.png"), dpi=150)
    plt.close()

    for fn in ("exp1_fpn_summary.csv", "exp2_lifecycle_recovery.csv", "v4_fpn_methods_comparison.png", "v4_lifecycle_recovery.png"):
        shutil.copy2(os.path.join(OUT_DIR, fn), os.path.join(REP_DIR, fn))

    ovf_tot = sum(r["overflow"] for r in rows) + sum(r["overflow"] for r in exp2_rows)
    print(f"\nDONE! Exp1={len(rows)} runs, Exp2={len(exp2_rows)} runs, Total Overflow={ovf_tot}. Outputs copied to {REP_DIR}")


if __name__ == "__main__":
    main()
