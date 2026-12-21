"""
========================================================================================
v2 Ablation Study: 2D 次像素極致化簡 (CLZ S7 0-mul / S8 / S9 / S10 / S13 vs decomp_max Q.8)
========================================================================================
完整驗證所有 @Certain Angle 實測序列 (15_NG / 16_NG / 17_NG，各 80,000 幀) 及回歸序列
(13_NG / 14_NG / Clean_Glass / Leo_4ips)，評估 CLZ S7 (6-cycle 0-mul, det S16) 與
CLZ S8 (det S18) 在極限降位寬下的精度、微抖動與硬體代價取捨。

輸出目錄:
  - ablation_output/v2_subpel_simplification/summary_table.csv
  - ablation_output/v2_subpel_simplification/v2_certain_angle_comparison.png
  - ablation_output/v2_subpel_simplification/v2_pareto_tradeoff.png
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
from tracker_core import NormalModeTracker
from fixed_point_core import FixedPointTracker

OUT_DIR = os.path.join(ROOT, "ablation_output", "v2_subpel_simplification")
REP_DIR = os.path.join(ROOT, "reports", "v2_subpel_latest")

VARIANTS = [
    {"id": "01_optnavi3x3",    "label": "01 optnavi3x3",   "numeric": "fixed", "subpixel_mode": "optnavi_3x3",              "hw": "0-mul / S(P+1) / 2 div"},
    {"id": "02_orig_decomp",   "label": "02 orig_decomp",  "numeric": "fixed", "subpixel_mode": "parabolic_2d_decomp",      "hw": "3x 8x8 / S16 / 6 div"},
    {"id": "03_decomp_max_q8", "label": "03 dmax Q.8",     "numeric": "fixed", "subpixel_mode": "parabolic_2d_decomp_max_q8","hw": "4x 10x10 / S19 / 6 div"},
    {"id": "04_clz_s7",        "label": "04 CLZ S7 (0mul)","numeric": "fixed", "subpixel_mode": "parabolic_2d_clz_s7",      "hw": "0-mul (6-cyc SA) / S16 / 2 div"},
    {"id": "05_clz_s8",        "label": "05 CLZ S8",       "numeric": "fixed", "subpixel_mode": "parabolic_2d_clz_s8",      "hw": "6x 8x8 (or 7c SA) / S18 / 2 div"},
    {"id": "06_clz_s9",        "label": "06 CLZ S9",       "numeric": "fixed", "subpixel_mode": "parabolic_2d_clz_s9",      "hw": "6x 9x9 / S20 / 2 div"},
    {"id": "07_clz_s10",       "label": "07 CLZ S10",      "numeric": "fixed", "subpixel_mode": "parabolic_2d_clz_s10",     "hw": "6x 10x10 / S22 / 2 div"},
    {"id": "08_clz_s13",       "label": "08 CLZ S13",      "numeric": "fixed", "subpixel_mode": "parabolic_2d",             "hw": "6x 13x13 / S28 / 2 div"},
    {"id": "09_float_2d",      "label": "09 float_2d",     "numeric": "float", "subpixel_mode": "float_2d",                 "hw": "Float32"},
]

DATASETS = [
    {
        "key": "15_NG",
        "raw_path": r"C:\Data\鋸齒不對稱\15_鋸齒不對稱(白鼠墊NG @Certain Angle with #10).raw",
        "filter_type": "box2_saddle3", "feat_bits": 4, "feat_shift": 5, "fpn_mode": "none",
        "ae_scalar": "none", "coast_sharp": 0, "is_circle": False, "fixed_seg": (10000, 20000),
    },
    {
        "key": "16_NG",
        "raw_path": r"C:\Data\鋸齒不對稱\16_鋸齒不對稱(白鼠墊NG @Certain Angle with #10).raw",
        "filter_type": "box2_saddle3", "feat_bits": 4, "feat_shift": 5, "fpn_mode": "none",
        "ae_scalar": "none", "coast_sharp": 0, "is_circle": False, "fixed_seg": None,
    },
    {
        "key": "17_NG",
        "raw_path": r"C:\Data\鋸齒不對稱\17_鋸齒不對稱(白鼠墊NG @Certain Angle with #10).raw",
        "filter_type": "box2_saddle3", "feat_bits": 4, "feat_shift": 5, "fpn_mode": "none",
        "ae_scalar": "none", "coast_sharp": 0, "is_circle": False, "fixed_seg": None,
    },
    {
        "key": "13_NG",
        "raw_path": r"C:\Data\鋸齒不對稱\13_鋸齒不對稱(白鼠墊NG).raw",
        "filter_type": "box2_saddle3", "feat_bits": 4, "feat_shift": 5, "fpn_mode": "none",
        "ae_scalar": "none", "coast_sharp": 0, "is_circle": False, "fixed_seg": None,
    },
    {
        "key": "14_NG",
        "raw_path": r"C:\Data\鋸齒不對稱\14_鋸齒不對稱(白鼠墊NG).raw",
        "filter_type": "box2_saddle3", "feat_bits": 4, "feat_shift": 5, "fpn_mode": "none",
        "ae_scalar": "none", "coast_sharp": 0, "is_circle": False, "fixed_seg": None,
    },
    {
        "key": "Clean_Glass",
        "raw_path": r"C:\Data\testPattern玻璃\20260529\Circle\Clean Glass\Radius 0.5 inch\P3950_Circle_0.5inch_1rev_1ips\Image\P3950_Circle_0.5inch_1rev_1ips-1.raw",
        "filter_type": "bandpass3x7", "feat_bits": 8, "feat_shift": 5, "fpn_mode": "csbc",
        "ae_scalar": "raw_sum", "coast_sharp": 128, "is_circle": True, "fixed_seg": None,
    },
    {
        "key": "Leo_4ips",
        "raw_path": r"C:\Data\DATA_FAMS\FAMS_GLASS\FAMS_Glass_Circle_1.0inch_4ips.raw",
        "filter_type": "bandpass3x7", "feat_bits": 4, "feat_shift": 8, "fpn_mode": "csbc",
        "ae_scalar": "raw_sum", "coast_sharp": 128, "is_circle": True, "fixed_seg": None,
    },
]


def _run_one(ds_cfg, var_cfg, bs_tbl_fixed, bg_cal_fixed, bs_tbl_float, ref_bg_float):
    t0 = time.perf_counter()
    raw_path = ds_cfg["raw_path"]
    header = OpniRawIO.read_header(raw_path)
    w, h = header["width"], header["height"]
    roi = (12, 12, 40, 40) if (w == 64 and h == 64) else None
    n_frames = header["num_frames"]
    roi_shape = (40, 40) if roi is not None else (h, w)
    bit_depth = header["bit_depth"]

    xy = np.zeros((n_frames, 2), dtype=np.float32)
    dxy = np.zeros((n_frames, 2), dtype=np.float32)

    if var_cfg["numeric"] == "fixed":
        tr = FixedPointTracker(
            search_radius=1, subpixel_scale=32, keyframe_dist=2.5, squal_th=5.0,
            use_corner_filter=False, use_bandpass_filter=True,
            bandpass_type=ds_cfg["filter_type"],
            feature_bits=ds_cfg["feat_bits"], feature_shift=ds_cfg["feat_shift"],
            subpixel_mode=var_cfg["subpixel_mode"],
            max_phys_v=4.0, max_accel=4.0, coast_decay_interval=0,
            coast_sharp_thd_q8=ds_cfg["coast_sharp"], coast_exit_cnt=1,
            static_bias_table_q8=bs_tbl_fixed, ae_scalar_mode=ds_cfg["ae_scalar"],
            bg_cal_level=bg_cal_fixed, online_csbc_mode="off", surface_mode="manual",
            raw_bits=bit_depth, roi_shape=roi_shape,
        )
        with open(raw_path, "rb") as f:
            for i in range(n_frames):
                fr = crop_roi(OpniRawIO.load_frame(f, header, i), roi)
                if fr is None:
                    n_frames = i
                    break
                r = tr.step(fr, i)
                xy[i, 0], xy[i, 1] = r["est_x"], r["est_y"]
                dxy[i, 0], dxy[i, 1] = r["est_dx"], r["est_dy"]
        fp = tr.get_fixed_point_stats()
        bw = tr.get_bitwidth_report()
        det_node = next((nd for nd in bw["nodes"] if nd["name"] == "subpel_det_or_den"), {})
        stats = {
            "overflow": int(fp["overflow_count"]) + int(bw["total_ovf_count"]),
            "fb1d": int(fp["subpel_fallback_1d_count"]),
            "rev_glitch": int(fp["reversal_glitches_before"]),
            "max_det_den": int(fp["max_subpel_det"]),
            "det_used_fmt": str(det_node.get("used_fmt", "")),
            "elapsed_s": round(time.perf_counter() - t0, 2),
        }
    else:
        tr = NormalModeTracker(
            search_radius=1, subpixel_scale=32, keyframe_dist=2.5, squal_th=5.0,
            v_alpha=0.25, fpn_model=None, use_corner_filter=False, use_bandpass_filter=True,
            bandpass_type=ds_cfg["filter_type"], max_phys_v=4.0,
            static_bias_table=bs_tbl_float, gain_norm_mode="none",
            ref_bg_level=ref_bg_float, predictor_mode="shift_iir", max_accel=4.0,
        )
        prev_dx, prev_dy, rev_glitch = 0.0, 0.0, 0
        with open(raw_path, "rb") as f:
            for i in range(n_frames):
                fr = crop_roi(OpniRawIO.load_frame(f, header, i), roi)
                if fr is None:
                    n_frames = i
                    break
                r = tr.step(fr, i)
                dx_v, dy_v = float(r["est_dx"]), float(r["est_dy"])
                xy[i, 0], xy[i, 1] = r["est_x"], r["est_y"]
                dxy[i, 0], dxy[i, 1] = dx_v, dy_v
                if (prev_dx * dx_v < 0.0 and abs(dx_v) <= 0.25) or (prev_dy * dy_v < 0.0 and abs(dy_v) <= 0.25):
                    rev_glitch += 1
                if dx_v != 0.0:
                    prev_dx = dx_v
                if dy_v != 0.0:
                    prev_dy = dy_v
        stats = {
            "overflow": 0, "fb1d": 0, "rev_glitch": rev_glitch,
            "max_det_den": 0, "det_used_fmt": "F32", "elapsed_s": round(time.perf_counter() - t0, 2),
        }

    return ds_cfg["key"], var_cfg["id"], xy[:n_frames], dxy[:n_frames], stats


def find_best_straight_seg(xy_ref, fixed_seg=None):
    """Find cleanest straight active motion segment (longest monotonic active run)."""
    n = len(xy_ref)
    if fixed_seg is not None:
        return fixed_seg[0], min(fixed_seg[1], n)
    # Find longest contiguous moving segment along principal direction
    step = np.diff(xy_ref, axis=0, prepend=xy_ref[:1])
    spd = np.hypot(step[:, 0], step[:, 1])
    active = spd > 0.005
    # Scan for longest active span (tolerate up to 50 still frames inside slow runs)
    best_s, best_e, best_len = int(n * 0.1), int(n * 0.2), 0
    # Use cumulative projection extrema window
    pts = xy_ref - np.mean(xy_ref, axis=0)
    _, eigvecs = np.linalg.eigh(np.cov(pts.T))
    proj = pts @ eigvecs[:, 1]
    # Split into 2000-frame windows and find max linearity window
    best_r2 = 1e9
    for s in range(0, n - 5000, 2000):
        e = s + 5000
        sub = xy_ref[s:e]
        disp = np.hypot(sub[-1, 0] - sub[0, 0], sub[-1, 1] - sub[0, 1])
        if disp < 10.0:
            continue
        p = sub - np.mean(sub, axis=0)
        vals, _ = np.linalg.eigh(np.cov(p.T))
        rmse = float(np.sqrt(max(0.0, vals[0])))
        if rmse < best_r2:
            best_r2 = rmse
            best_s, best_e = s, e
    if best_e - best_s >= 2000:
        return best_s, best_e
    return int(n * 0.1), int(n * 0.3)


def compute_perp_residual(xy, s0, s1):
    sub = xy[s0:s1].astype(np.float64)
    pts = sub - np.mean(sub, axis=0)
    _, eigvecs = np.linalg.eigh(np.cov(pts.T))
    normal = eigvecs[:, 0]
    if normal[1] < 0:
        normal = -normal
    perp = pts @ normal
    return perp, float(np.sqrt(np.mean(perp ** 2))), float(np.ptp(perp))


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    os.makedirs(REP_DIR, exist_ok=True)

    # Precompute CSBC tables once per circle dataset
    csbc_cache = {}
    for ds in DATASETS:
        if not os.path.exists(ds["raw_path"]):
            print(f"[SKIP] Missing dataset: {ds['raw_path']}")
            continue
        if ds["fpn_mode"] == "csbc":
            hdr = OpniRawIO.read_header(ds["raw_path"])
            roi = (12, 12, 40, 40) if (hdr["width"] == 64 and hdr["height"] == 64) else None
            roi_shape = (40, 40) if roi is not None else (hdr["height"], hdr["width"])
            proto_fp = FixedPointTracker(
                search_radius=1, use_corner_filter=False, use_bandpass_filter=True,
                bandpass_type=ds["filter_type"], feature_bits=ds["feat_bits"],
                feature_shift=ds["feat_shift"], raw_bits=hdr["bit_depth"], roi_shape=roi_shape,
            )
            with open(ds["raw_path"], "rb") as fc:
                bs_fx, bg_fx = FixedPointTracker.calibrate_csbc_table_fixed(
                    lambda idx: crop_roi(OpniRawIO.load_frame(fc, hdr, idx), roi),
                    hdr["num_frames"], proto_fp.preprocess_frame_int, max_lag=4, return_bg_cal=True,
                )
            proto_fl = NormalModeTracker(
                search_radius=1, fpn_model=None, use_corner_filter=False,
                use_bandpass_filter=True, bandpass_type=ds["filter_type"], gain_norm_mode="none",
            )
            with open(ds["raw_path"], "rb") as fc:
                bs_fl = NormalModeTracker.calibrate_csbc_table(
                    lambda idx: crop_roi(OpniRawIO.load_frame(fc, hdr, idx), roi),
                    hdr["num_frames"], proto_fl.preprocess_frame, max_lag=4,
                )
            csbc_cache[ds["key"]] = (bs_fx, bg_fx, bs_fl, proto_fl.ref_bg_level)
        else:
            csbc_cache[ds["key"]] = (None, None, None, None)

    active_ds = [ds for ds in DATASETS if os.path.exists(ds["raw_path"])]
    print(f"Launching {len(active_ds)} datasets x {len(VARIANTS)} variants = {len(active_ds)*len(VARIANTS)} jobs on 10 workers...")

    all_res = {ds["key"]: {} for ds in active_ds}
    with ProcessPoolExecutor(max_workers=10) as ex:
        futs = []
        for ds in active_ds:
            bs_fx, bg_fx, bs_fl, ref_fl = csbc_cache[ds["key"]]
            for v in VARIANTS:
                futs.append(ex.submit(_run_one, ds, v, bs_fx, bg_fx, bs_fl, ref_fl))
        for fut in as_completed(futs):
            dkey, vid, xy, dxy, st = fut.result()
            all_res[dkey][vid] = {"xy": xy, "dxy": dxy, "stats": st}
            print(f"  [{dkey:11s}] {vid:18s} | ovf={st['overflow']} | fb1d={st['fb1d']:6d} | rev={st['rev_glitch']:6d} | det={st['det_used_fmt']:>4s} ({st['elapsed_s']:.1f}s)")

    summary_rows = []
    seg_cache = {}
    for ds in active_ds:
        dk = ds["key"]
        ref_xy = all_res[dk]["09_float_2d"]["xy"].astype(np.float64)
        s0, s1 = find_best_straight_seg(ref_xy, ds["fixed_seg"])
        seg_cache[dk] = (s0, s1)
        for v in VARIANTS:
            vid = v["id"]
            xy = all_res[dk][vid]["xy"].astype(np.float64)
            dxy = all_res[dk][vid]["dxy"].astype(np.float64)
            st = all_res[dk][vid]["stats"]
            diff_dist = np.hypot(xy[:, 0] - ref_xy[:, 0], xy[:, 1] - ref_xy[:, 1])
            diff_rmse = float(np.sqrt(np.mean(diff_dist ** 2)))
            dd = np.diff(dxy[1:], axis=0)
            std_dd = float(np.sqrt(np.mean(dd ** 2)))
            row = {
                "Dataset": dk,
                "Method": vid,
                "HW_Spec": v["hw"],
                "Overflow": st["overflow"],
                "FB1D": st["fb1d"],
                "rev_glitch": st["rev_glitch"],
                "std_dd": round(std_dd, 4),
                "Diff_vs_Float2D_RMSE": round(diff_rmse, 4),
                "Max_Det_Den": st["max_det_den"],
                "Det_Used_Fmt": st["det_used_fmt"],
            }
            if not ds["is_circle"]:
                perp, prmse, pptp = compute_perp_residual(xy, s0, s1)
                all_res[dk][vid]["perp"] = perp
                row["perp_RMSE"] = round(prmse, 4)
                row["perp_ptp"] = round(pptp, 4)
                row["E_close"] = ""
                row["RadRMSE"] = ""
                row["Global_RMSE"] = ""
            else:
                e_close = float(np.hypot(xy[-1, 0] - xy[0, 0], xy[-1, 1] - xy[0, 1]))
                _, _, _, rad_rmse, _, glb_rmse, _ = compute_circle_and_global_rmse(xy[:, 0], xy[:, 1], ds["raw_path"])
                row["perp_RMSE"] = ""
                row["perp_ptp"] = ""
                row["E_close"] = round(e_close, 2)
                row["RadRMSE"] = round(rad_rmse, 2)
                row["Global_RMSE"] = round(glb_rmse, 2)
            summary_rows.append(row)

    csv_path = os.path.join(OUT_DIR, "summary_table.csv")
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(summary_rows[0].keys()))
        w.writeheader()
        w.writerows(summary_rows)
    shutil.copy2(csv_path, os.path.join(REP_DIR, "summary_table.csv"))

    # Plot 1: 15_NG / 16_NG / 17_NG Certain-Angle Side-by-Side Perp Residual Comparison
    ca_keys = [k for k in ("15_NG", "16_NG", "17_NG") if k in all_res]
    if ca_keys:
        fig, axes = plt.subplots(len(ca_keys), 3, figsize=(16, 4.2 * len(ca_keys)), sharex=False)
        if len(ca_keys) == 1:
            axes = np.expand_dims(axes, axis=0)
        plot_groups = [
            ("舊版 decomp (誤殺方波)", "02_orig_decomp", "#dc2626"),
            ("CLZ S7 (0-mul, det S16)", "04_clz_s7", "#d97706"),
            ("CLZ S8 / S9 (低抖動勝出)", "05_clz_s8", "#2563eb"),
        ]
        for r_i, dk in enumerate(ca_keys):
            s0, s1 = seg_cache[dk]
            w_end = min(len(all_res[dk]["09_float_2d"]["perp"]), 1500)
            t_ax = np.arange(s0, s0 + w_end)
            ref_p = all_res[dk]["09_float_2d"]["perp"][:w_end]
            for c_i, (ptitle, vid, col) in enumerate(plot_groups):
                ax = axes[r_i, c_i]
                p = all_res[dk][vid]["perp"][:w_end]
                ax.plot(t_ax, ref_p, color="#94a3b8", linestyle="--", linewidth=1.0, label="float_2d")
                ax.plot(t_ax, p, color=col, linewidth=1.1, label=vid)
                if r_i == 0:
                    ax.set_title(ptitle, fontsize=11, fontweight="bold")
                if c_i == 0:
                    ax.set_ylabel(f"{dk} 垂直誤差 (px)", fontsize=10)
                ax.set_ylim(-0.65, 0.65)
                ax.grid(True, linestyle=":", alpha=0.5)
                ax.legend(loc="upper right", fontsize=8)
        plt.suptitle("All @Certain Angle (15_NG / 16_NG / 17_NG): 舊版 decomp 方波 vs CLZ S7 (0-mul) vs CLZ S8", fontsize=13, fontweight="bold")
        plt.tight_layout(rect=[0, 0, 1, 0.96])
        p1 = os.path.join(OUT_DIR, "v2_certain_angle_comparison.png")
        plt.savefig(p1, dpi=150)
        plt.close()
        shutil.copy2(p1, os.path.join(REP_DIR, "v2_certain_angle_comparison.png"))

    # Plot 2: Pareto Trade-off across 15_NG/16_NG/17_NG (perp_RMSE vs rev_glitch)
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13, 5))
    cmp_vids = ["02_orig_decomp", "03_decomp_max_q8", "04_clz_s7", "05_clz_s8", "06_clz_s9", "07_clz_s10", "08_clz_s13"]
    labels = [v.split("_", 1)[1] for v in cmp_vids]
    mean_perp = []
    mean_rev = []
    for vid in cmp_vids:
        rs = [r for r in summary_rows if r["Dataset"] in ca_keys and r["Method"] == vid]
        mean_perp.append(np.mean([r["perp_RMSE"] for r in rs]))
        mean_rev.append(np.mean([r["rev_glitch"] for r in rs]))
    cols = ["#dc2626", "#7c3aed", "#f59e0b", "#059669", "#2563eb", "#0284c7", "#475569"]
    ax1.bar(labels, mean_perp, color=cols)
    ax1.set_title("平均直線垂直誤差 perp_RMSE (15/16/17_NG 越小越好)", fontsize=11, fontweight="bold")
    ax1.set_ylabel("perp_RMSE (px)")
    ax1.tick_params(axis="x", rotation=25)
    ax1.grid(axis="y", linestyle=":", alpha=0.5)

    ax2.bar(labels, mean_rev, color=cols)
    ax2.set_title("平均高頻換向微抖動 rev_glitch (15/16/17_NG 越小越好)", fontsize=11, fontweight="bold")
    ax2.set_ylabel("rev_glitch (count)")
    ax2.tick_params(axis="x", rotation=25)
    ax2.grid(axis="y", linestyle=":", alpha=0.5)

    plt.tight_layout()
    p2 = os.path.join(OUT_DIR, "v2_pareto_tradeoff.png")
    plt.savefig(p2, dpi=150)
    plt.close()
    shutil.copy2(p2, os.path.join(REP_DIR, "v2_pareto_tradeoff.png"))

    print("\n=== SUMMARY CHECK (OVERFLOW TOTAL) ===")
    total_ovf = sum(r["Overflow"] for r in summary_rows)
    print(f"Total Overflow across all {len(summary_rows)} runs = {total_ovf}")
    for dk in [d["key"] for d in active_ds]:
        print(f"\n--- {dk} ---")
        for r in summary_rows:
            if r["Dataset"] == dk:
                if r["perp_RMSE"] != "":
                    print(f"  {r['Method']:18s} | Ovf={r['Overflow']} | FB1D={r['FB1D']:6d} | rev={r['rev_glitch']:6d} | perp_RMSE={r['perp_RMSE']:.4f} | ptp={r['perp_ptp']:.4f} | vsF32={r['Diff_vs_Float2D_RMSE']:.4f} | det={r['Det_Used_Fmt']}")
                else:
                    print(f"  {r['Method']:18s} | Ovf={r['Overflow']} | FB1D={r['FB1D']:6d} | rev={r['rev_glitch']:6d} | E={r['E_close']:.2f} | Rad={r['RadRMSE']:.2f} | Glb={r['Global_RMSE']:.2f} | det={r['Det_Used_Fmt']}")


if __name__ == "__main__":
    main()
