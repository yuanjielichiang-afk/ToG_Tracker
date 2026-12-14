"""
========================================================================================
ToG_Tracker: Filter & CSBC Physics Hypotheses Ablation Study (Part B)
========================================================================================
獨立控制變因消融驗證腳本 (全程 --numeric-mode fixed, SurfaceMode=manual, Overflow=0)：
  - Exp 0: 同步更新 2602 5 向次像素基準表 (含 2 步 Gauss-Seidel approx 最新數據)
  - Exp 1: 剖析「corner 消方波」與「3x7 直線微幅上下波浪」的物理根因 (14 & 13 白鼠墊 NG)
  - Exp 2: 檢驗 (box2+saddle3) + CSBC 在 5 大玻璃資料集的真實實力 (vs bandpass3x7 + CSBC)
  - Exp 3: 數學 + 實測驗證「去 Lens Shading 與玻璃微塵 SNR」猜想 (Clean_1.0ips & Dirty_0.1ips)

所有結果輸出至 ablation_output/filter_csbc_study/，不污染正式 normal_mode_output/。
========================================================================================
"""

import os
import sys
import csv
import math
import json
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from step1_anchor_and_textureless_analyzer import OpniRawIO
from fixed_point_core import (
    FixedPointTracker,
    _extract_parabolic_linear_sys,
    csd_bandpass3x7_int,
    box2_saddle3_int,
)
from run_normal_mode import compute_circle_and_global_rmse

OUT_DIR = os.path.join(SCRIPT_DIR, "ablation_output", "filter_csbc_study")
os.makedirs(OUT_DIR, exist_ok=True)

P_14       = r"C:\Data\鋸齒不對稱\14_鋸齒不對稱(白鼠墊NG).raw"
P_13       = r"C:\Data\鋸齒不對稱\13_鋸齒不對稱(白鼠墊NG).raw"
P_0005     = r"C:\Data\testPattern玻璃\Circle_R0.1inch_IPS0.005_Glass\POS1-1.raw"
P_DIRTY_01 = r"C:\Data\testPattern玻璃\20260529\Circle\Dirty Glass\Radius 0.5 inch\P3950_Circle_0.5inch_1rev_0.1ips\Image\P3950_Circle_0.5inch_1rev_0.1ips-1.raw"
P_CLEAN_01 = r"C:\Data\testPattern玻璃\20260529\Circle\Clean Glass\Radius 0.5 inch\P3950_Circle_0.5inch_1rev_0.1ips\Image\P3950_Circle_0.5inch_1rev_0.1ips-2.raw"
P_CLEAN_1  = r"C:\Data\testPattern玻璃\20260529\Circle\Clean Glass\Radius 0.5 inch\P3950_Circle_0.5inch_1rev_1ips\Image\P3950_Circle_0.5inch_1rev_1ips-1.raw"
P_LEO_4    = r"C:\Data\DATA_FAMS\FAMS_GLASS\FAMS_Glass_Circle_1.0inch_4ips.raw"


def load_frames(raw_path, roi=None):
    hdr = OpniRawIO.read_header(raw_path)
    nf = hdr["num_frames"]
    frames = []
    with open(raw_path, "rb") as f:
        for i in range(nf):
            fr = OpniRawIO.load_frame(f, hdr, i)
            if roi is not None:
                x0, y0, w, h = roi
                fr = fr[y0:y0 + h, x0:x0 + w]
            frames.append(fr)
    return frames, hdr


def fit_line_perp_metrics(xs, ys):
    """對一段 2D 直線軌跡做 TLS (PCA) 最佳直線擬合，回傳 (Line_RMSE, Max_Dev)"""
    pts = np.column_stack([xs, ys])
    mean = np.mean(pts, axis=0)
    centered = pts - mean
    _, _, vt = np.linalg.svd(centered, full_matrices=False)
    normal = vt[-1]  # 最小奇異值方向即為法向量
    perp = np.abs(centered @ normal)
    return float(np.sqrt(np.mean(perp ** 2))), float(np.max(perp))


def run_exp0_2step_approx_update(f14, f13):
    print("\n" + "=" * 105)
    print("EXP 0: 2602 5-Way Subpixel Update (2-Step Gauss-Seidel approx_fixed)")
    print("=" * 105)
    modes = [
        ("optnavi_3x3",         "2601 Old (optnavi_3x3)"),
        ("parabolic_1d_proj",   "Tier1 (1D proj, 0-mul)"),
        ("parabolic_2d_approx", "Tier2 (2D approx 2-step)"),
        ("parabolic_2d_decomp", "Tier3 (2D decomp)"),
        ("parabolic_2d",        "Full 2D (CLZ S13)"),
    ]
    summary = {}
    for ds_name, frames in [("14_MousePad_NG", f14), ("13_MousePad_NG", f13)]:
        print(f"\n[{ds_name} | box2_saddle3 4b>>5 | fpn=none]")
        trajs = {}
        rows = {}
        for sm, lbl in modes:
            trk = FixedPointTracker(
                search_radius=1, subpixel_scale=32, keyframe_dist=2.5, squal_th=5.0,
                use_corner_filter=False, use_bandpass_filter=True, bandpass_type="box2_saddle3",
                feature_bits=4, feature_shift=5, subpixel_mode=sm,
                max_phys_v=4.0, max_accel=4.0, coast_decay_interval=0, coast_sharp_thd_q8=0,
                static_bias_table_q8=None, ae_scalar_mode="none"
            )
            xs, ys, dxs, dys = [], [], [], []
            for i, fr in enumerate(frames):
                r = trk.step(fr, i)
                xs.append(r["est_x"]); ys.append(r["est_y"])
                dxs.append(r["est_dx"]); dys.append(r["est_dy"])
            xs, ys, dxs, dys = map(np.array, (xs, ys, dxs, dys))
            trajs[sm] = (xs, ys)
            st = trk.get_fixed_point_stats()
            std_dd = float(np.hypot(np.std(np.diff(dxs)), np.std(np.diff(dys))))
            rows[sm] = {"lbl": lbl, "std_dd": std_dd, "ovf": st["overflow_count"], "req_bits": st["corr_acc_req_bits"]}
        xr, yr = trajs["parabolic_2d"]
        for sm, lbl in modes:
            xm, ym = trajs[sm]
            diff = float(np.sqrt(np.mean((xm - xr) ** 2 + (ym - yr) ** 2)))
            rows[sm]["diff_full2d"] = diff
            print(f"  {lbl:26s} | std_dd={rows[sm]['std_dd']:.4f} | Diff_vs_Full2D={diff:.4f}px | CorrReqBits=S{rows[sm]['req_bits']} | Ovf={rows[sm]['ovf']}")
        summary[ds_name] = rows
    return summary


def run_exp1_square_wave_and_3x7_wobble(f14, f13):
    print("\n" + "=" * 105)
    print("EXP 1: Corner Square-Wave Elimination & 3x7 Straight-Line Wobble Root Cause")
    print("=" * 105)
    configs = [
        ("1_b2s3_4b5_opt3x3",  "box2_saddle3", 4, 5, "optnavi_3x3",         "b2s3(4b>>5) + optnavi_3x3"),
        ("2_optctrl_4b5_3x3",  "optnavi_ctrl", 4, 5, "optnavi_3x3",         "optnavi_ctrl(4b>>5) + optnavi_3x3"),
        ("3_b2s3_4b5_decomp",  "box2_saddle3", 4, 5, "parabolic_2d_decomp", "b2s3(4b>>5) + parabolic_2d_decomp"),
        ("4_bp3x7_4b8_decomp", "bandpass3x7",  4, 8, "parabolic_2d_decomp", "bp3x7(4b>>8) + parabolic_2d_decomp"),
        ("5_bp3x7_8b5_decomp", "bandpass3x7",  8, 5, "parabolic_2d_decomp", "bp3x7(8b>>5) + parabolic_2d_decomp"),
        ("6_bp3x7_4b9_decomp", "bandpass3x7",  4, 9, "parabolic_2d_decomp", "bp3x7(4b>>9) + parabolic_2d_decomp"),
    ]

    # 在 14 號與 13 號上，先取一段清晰連續斜直線段做 Line_RMSE (例如 f=2500..4500 持續單向斜線)
    # 我們在腳本中自動尋找移動距離最大、方向穩定的 1500 幀直線段，確保公平！
    exp1_rows = []
    plot_data_14 = {}

    for ds_name, frames in [("14_MousePad_NG", f14), ("13_MousePad_NG", f13)]:
        print(f"\n--- Dataset: {ds_name} (40x40 ROI, fpn=none) ---")
        seg_start, seg_end = None, None
        for cid, flt, fb, fs, sm, lbl in configs:
            trk = FixedPointTracker(
                search_radius=1, subpixel_scale=32, keyframe_dist=2.5, squal_th=5.0,
                use_corner_filter=False, use_bandpass_filter=True, bandpass_type=flt,
                feature_bits=fb, feature_shift=fs, subpixel_mode=sm,
                max_phys_v=4.0, max_accel=4.0, coast_decay_interval=0, coast_sharp_thd_q8=0,
                static_bias_table_q8=None, ae_scalar_mode="none"
            )
            a5_ratios = []
            dx_dy_ratios = []
            orig_sub = trk._compute_subpixel
            def _hook(patch, _orig=orig_sub, _a5=a5_ratios, _dd=dx_dy_ratios):
                a1, a2, d_x, d_y, a5 = _extract_parabolic_linear_sys(patch)
                if d_x > 0 and d_y > 0:
                    denom = math.sqrt(float(d_x) * float(d_y))
                    if denom > 1e-6:
                        _a5.append(abs(float(a5)) / denom)
                    _dd.append(float(d_x) / float(d_y))
                return _orig(patch)
            trk._compute_subpixel = _hook

            xs, ys, dxs, dys = [], [], [], []
            for i, fr in enumerate(frames):
                r = trk.step(fr, i)
                xs.append(r["est_x"]); ys.append(r["est_y"])
                dxs.append(r["est_dx"]); dys.append(r["est_dy"])
            xs, ys, dxs, dys = map(np.array, (xs, ys, dxs, dys))

            # 用第一組參考 (或固定 f=2800..4300，檢查是否單調直線) 決定統一的直線評估區間
            if seg_start is None:
                # 掃描找出 1200 幀視窗中「淨位移 / 路徑長」最接近 1 且淨位移 > 10 px 的最長純直線段
                best_score, best_s = -1.0, 2500
                win = 1200
                for s in range(500, len(xs) - win - 1, 200):
                    net = math.hypot(xs[s + win] - xs[s], ys[s + win] - ys[s])
                    if net > 8.0:
                        l_rmse_tmp, _ = fit_line_perp_metrics(xs[s:s + win], ys[s:s + win])
                        sc = net / (l_rmse_tmp + 0.05)
                        if sc > best_score:
                            best_score, best_s = sc, s
                seg_start, seg_end = best_s, best_s + win
                print(f"  [Auto Straight Segment] frames [{seg_start}..{seg_end}] (net_disp={math.hypot(xs[seg_end]-xs[seg_start], ys[seg_end]-ys[seg_start]):.2f}px)")

            line_rmse, max_dev = fit_line_perp_metrics(xs[seg_start:seg_end], ys[seg_start:seg_end])
            std_dd = float(np.hypot(np.std(np.diff(dxs)), np.std(np.diff(dys))))
            st = trk.get_fixed_point_stats()
            mean_a5 = float(np.mean(a5_ratios)) if a5_ratios else 0.0
            mean_dxdy = float(np.mean(dx_dy_ratios)) if dx_dy_ratios else 0.0

            row = {
                "dataset": ds_name, "config": lbl,
                "mean_a5_coupling": round(mean_a5, 4),
                "mean_dx_dy_ratio": round(mean_dxdy, 3),
                "line_rmse_px": round(line_rmse, 4),
                "max_dev_px": round(max_dev, 4),
                "std_dd": round(std_dd, 4),
                "sat_pct": round(st["feature_sat_rate_pct"], 2),
                "ovf": st["overflow_count"],
                "corr_req_bits": st["corr_acc_req_bits"],
            }
            exp1_rows.append(row)
            print(
                f"  {lbl:36s} | |a5|/sqrt(dxdy)={mean_a5:.4f} | dx/dy={mean_dxdy:.3f} | "
                f"LineRMSE={line_rmse:.4f}px | MaxDev={max_dev:.4f}px | std_dd={std_dd:.4f} | "
                f"Sat={st['feature_sat_rate_pct']:5.2f}% | Ovf={st['overflow_count']}"
            )
            if ds_name == "14_MousePad_NG":
                plot_data_14[cid] = {
                    "lbl": lbl, "xs": xs, "ys": ys, "a5": np.array(a5_ratios),
                    "seg_s": seg_start, "seg_e": seg_end
                }

    # 繪製 Exp 1 圖表：左圖 300 幀直線放大疊加，右圖 |a5|/sqrt(dx*dy) 分佈直方圖
    fig, axes = plt.subplots(1, 2, figsize=(15, 6), dpi=140)
    colors = ["#d62728", "#2ca02c", "#1f77b4", "#ff7f0e", "#9467bd", "#8c564b"]
    for idx, (cid, _, _, _, _, _) in enumerate(configs):
        d = plot_data_14[cid]
        s0 = d["seg_s"] + 200
        s1 = s0 + 300
        # 平移起點對齊 (0, 0) 便於直觀比較平直度與波浪
        x_seg = d["xs"][s0:s1] - d["xs"][s0]
        y_seg = d["ys"][s0:s1] - d["ys"][s0]
        axes[0].plot(x_seg, y_seg, lw=1.3, label=d["lbl"], color=colors[idx], alpha=0.9)
        axes[1].hist(d["a5"], bins=50, range=(0.0, 1.0), density=True, histtype="step", lw=1.6,
                     label=f"{d['lbl']} (mean={np.mean(d['a5']):.3f})", color=colors[idx])

    axes[0].set_title("14_MousePad_NG: 300-Frame Straight-Line Zoom (Aligned Start)", fontsize=11)
    axes[0].set_xlabel("Delta X (px)")
    axes[0].set_ylabel("Delta Y (px)")
    axes[0].set_aspect("equal")
    axes[0].grid(True, alpha=0.3)
    axes[0].legend(fontsize=8)

    axes[1].set_title("14_MousePad_NG: Cross-Coupling |a5| / sqrt(d_x * d_y) Distribution", fontsize=11)
    axes[1].set_xlabel("|a5| / sqrt(d_x * d_y)")
    axes[1].set_ylabel("Density")
    axes[1].grid(True, alpha=0.3)
    axes[1].legend(fontsize=8)

    plt.tight_layout()
    p_fig1 = os.path.join(OUT_DIR, "exp1_straight_zoom_and_a5_hist.png")
    plt.savefig(p_fig1)
    plt.close()
    print(f"Saved Exp 1 plot: {p_fig1}")
    return exp1_rows


def run_exp2_glass_b2s3_vs_bp3x7():
    print("\n" + "=" * 105)
    print("EXP 2: (box2+saddle3) + CSBC vs bandpass3x7 + CSBC on 5 Glass Datasets")
    print("=" * 105)
    datasets = [
        ("0.1in_Glass_0.005ips", P_0005,     None),
        ("0.5in_Dirty_0.1ips-1", P_DIRTY_01, None),
        ("0.5in_Clean_0.1ips-2", P_CLEAN_01, None),
        ("0.5in_Clean_1.0ips-1", P_CLEAN_1,  None),
        ("Leo_1.0inch_4ips",     P_LEO_4,    (12, 12, 40, 40)),
    ]
    # (label, filter, bits, shift, use_csbc, sharp_thd)
    combos = [
        ("bp3x7  8b>>5 + CSBC (s128)", "bandpass3x7",  8, 5, True,  128),
        ("bp3x7  4b>>8 + CSBC (s128)", "bandpass3x7",  4, 8, True,  128),
        ("bp3x7  4b>>9 + CSBC (s128)", "bandpass3x7",  4, 9, True,  128),
        ("b2s3   8b>>1 + CSBC (s128)", "box2_saddle3", 8, 1, True,  128),
        ("b2s3   8b>>2 + CSBC (s128)", "box2_saddle3", 8, 2, True,  128),
        ("b2s3   4b>>4 + CSBC (s128)", "box2_saddle3", 4, 4, True,  128),
        ("b2s3   4b>>5 + CSBC (s128)", "box2_saddle3", 4, 5, True,  128),
        ("b2s3   8b>>1 + CSBC (s0)",   "box2_saddle3", 8, 1, True,  0),
        ("b2s3   4b>>5 + CSBC (s0)",   "box2_saddle3", 4, 5, True,  0),
        ("b2s3   8b>>1 + NONE (s0)",   "box2_saddle3", 8, 1, False, 0),
    ]

    exp2_rows = []
    plot_trajs = {"0.5in_Clean_1.0ips-1": {}, "0.5in_Clean_0.1ips-2": {}}

    for ds_name, rp, roi in datasets:
        frames, _ = load_frames(rp, roi=roi)
        N = len(frames)
        print(f"\n--- Dataset: {ds_name} (N={N}) ---")
        bs_cache = {}
        for lbl, flt, fb, fs, use_csbc, sharp in combos:
            bs_tbl, bg_cal = None, None
            if use_csbc:
                ck = (flt, fb, fs)
                if ck not in bs_cache:
                    proto = FixedPointTracker(
                        search_radius=1, use_bandpass_filter=True, bandpass_type=flt,
                        feature_bits=fb, feature_shift=fs
                    )
                    bs_cache[ck] = FixedPointTracker.calibrate_csbc_table_fixed(
                        lambda i: frames[i], N, proto.preprocess_frame_int, max_lag=4, return_bg_cal=True
                    )
                bs_tbl, bg_cal = bs_cache[ck]

            trk = FixedPointTracker(
                search_radius=1, subpixel_scale=32, keyframe_dist=2.5, squal_th=5.0,
                use_corner_filter=False, use_bandpass_filter=True, bandpass_type=flt,
                feature_bits=fb, feature_shift=fs, subpixel_mode="parabolic_2d_decomp",
                max_phys_v=4.0, max_accel=4.0, coast_decay_interval=0, coast_sharp_thd_q8=sharp,
                static_bias_table_q8=bs_tbl, ae_scalar_mode=("raw_sum" if use_csbc else "none"), bg_cal_level=bg_cal
            )
            xs, ys = [], []
            for i, fr in enumerate(frames):
                r = trk.step(fr, i)
                xs.append(r["est_x"]); ys.append(r["est_y"])
            xs, ys = np.array(xs), np.array(ys)
            ec = float(np.hypot(xs[-1], ys[-1]))
            _, _, r_est, rad_rmse, aspect, glb_rmse, _ = compute_circle_and_global_rmse(xs, ys, rp)
            st = trk.get_fixed_point_stats()
            dg = trk.get_diagnostics()
            row = {
                "dataset": ds_name, "config": lbl,
                "glb_rmse": round(glb_rmse, 2), "rad_rmse": round(rad_rmse, 2),
                "e_close": round(ec, 2), "coast_pct": dg["coast_ratio_pct"],
                "sharp_rej": dg["coast_sharp_rejects"], "sat_pct": round(st["feature_sat_rate_pct"], 2),
                "max_filt_acc": st["max_filter_acc"], "ovf": st["overflow_count"],
            }
            exp2_rows.append(row)
            print(
                f"  {lbl:28s} | Glb={glb_rmse:7.2f} | Rad={rad_rmse:6.2f} | Ec={ec:7.2f} | "
                f"Coast={dg['coast_ratio_pct']:5.2f}% | SharpRej={dg['coast_sharp_rejects']:4d} | "
                f"Sat={st['feature_sat_rate_pct']:5.2f}% | MaxFilt={st['max_filter_acc']:5d} | Ovf={st['overflow_count']}"
            )
            if ds_name in plot_trajs and lbl in (
                "bp3x7  8b>>5 + CSBC (s128)",
                "bp3x7  4b>>8 + CSBC (s128)",
                "b2s3   8b>>1 + CSBC (s128)",
                "b2s3   8b>>1 + CSBC (s0)",
                "b2s3   4b>>5 + CSBC (s128)",
                "b2s3   8b>>1 + NONE (s0)",
            ):
                plot_trajs[ds_name][lbl] = (xs, ys, glb_rmse)

    fig, axes = plt.subplots(1, 2, figsize=(14, 6.5), dpi=140)
    for ax, ds_name in zip(axes, ["0.5in_Clean_1.0ips-1", "0.5in_Clean_0.1ips-2"]):
        for lbl, (xs, ys, glb) in plot_trajs[ds_name].items():
            ax.plot(xs, ys, lw=1.2, label=f"{lbl} (Glb={glb:.1f}px)")
        ax.set_title(f"{ds_name}: bp3x7 vs box2_saddle3 (+CSBC)", fontsize=11)
        ax.set_xlabel("X (px)")
        ax.set_ylabel("Y (px)")
        ax.set_aspect("equal")
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=7.5)
    plt.tight_layout()
    p_fig2 = os.path.join(OUT_DIR, "exp2_glass_trajectories_ab.png")
    plt.savefig(p_fig2)
    plt.close()
    print(f"Saved Exp 2 plot: {p_fig2}")
    return exp2_rows


def run_exp3_lens_shading_and_dust_snr():
    print("\n" + "=" * 105)
    print("EXP 3: Lens Shading Rejection & Moving Dust SNR (100-Frame Sample, L1-Normalized)")
    print("=" * 105)
    exp3_rows = []
    for ds_name, rp in [("Clean_1.0ips-1", P_CLEAN_1), ("Dirty_0.1ips-1", P_DIRTY_01)]:
        frames, _ = load_frames(rp)
        N = len(frames)
        # 抽樣 100 幀 (避開靜止前段，取活躍移動段)
        s0 = max(350, N // 10)
        s1 = min(N - 60, int(N * 0.85))
        idxs = np.linspace(s0, s1, 100, dtype=int)
        lag = max(20, (s1 - s0) // 15)

        print(f"\n--- Dataset: {ds_name} (100 sampled frames, lag={lag}) ---")
        for flt, l1_norm, fb, fs in [
            ("bandpass3x7",  288.0, 8, 5),
            ("box2_saddle3",  16.0, 8, 1),
        ]:
            # 1. L1 正規化濾波響應 (不做飽和截斷，檢驗純濾波核物理特性)
            raw_outs = []
            diff_outs = []
            for idx in idxs:
                x1 = frames[idx].astype(np.int32)
                x2 = frames[min(N - 1, idx + lag)].astype(np.int32)
                if flt == "bandpass3x7":
                    f1, _, _, _, _ = csd_bandpass3x7_int(x1, shift_bits=0, feat_bits=24)
                    f2, _, _, _, _ = csd_bandpass3x7_int(x2, shift_bits=0, feat_bits=24)
                else:
                    f1, _, _, _, _ = box2_saddle3_int(x1, shift_bits=0, feat_bits=24)
                    f2, _, _, _, _ = box2_saddle3_int(x2, shift_bits=0, feat_bits=24)
                n1 = f1.astype(np.float64) / l1_norm
                n2 = f2.astype(np.float64) / l1_norm
                raw_outs.append(n1)
                diff_outs.append((n1 - n2) / math.sqrt(2.0))

            stack = np.stack(raw_outs, axis=0)
            static_bg_map = np.mean(stack, axis=0)
            static_bg_std = float(np.std(static_bg_map))
            moving_dust_std = float(np.std(np.stack(diff_outs, axis=0)))
            snr = moving_dust_std / max(1e-9, static_bg_std)

            # 2. 扣完 B_S 後的 3x3 相關曲面主峰銳利度與旁瓣比
            proto = FixedPointTracker(
                search_radius=1, use_bandpass_filter=True, bandpass_type=flt,
                feature_bits=fb, feature_shift=fs
            )
            bs_tbl, bg_cal = FixedPointTracker.calibrate_csbc_table_fixed(
                lambda i: frames[i], N, proto.preprocess_frame_int, max_lag=4, return_bg_cal=True
            )
            trk = FixedPointTracker(
                search_radius=1, use_bandpass_filter=True, bandpass_type=flt,
                feature_bits=fb, feature_shift=fs, static_bias_table_q8=bs_tbl,
                ae_scalar_mode="raw_sum", bg_cal_level=bg_cal
            )
            peaks, peak_to_nb, sharp_ratios = [], [], []
            for idx in idxs:
                cf = trk.preprocess_frame_int(frames[idx])
                surf = np.zeros((3, 3), dtype=np.float64)
                for dy in (-1, 0, 1):
                    for dx in (-1, 0, 1):
                        surf[dy + 1, dx + 1] = trk.eval_cov_fixed_q8(cf, cf, dx, dy, apply_csbc=True)
                pk = surf[1, 1]
                nb_mean = (np.sum(surf) - pk) / 8.0
                if pk > 100:
                    peaks.append(pk)
                    peak_to_nb.append(pk / (abs(nb_mean) + 1e-6))
                    sharp_ratios.append((9.0 * pk - np.sum(surf)) / pk)

            row = {
                "dataset": ds_name, "filter": flt, "l1_norm": l1_norm,
                "static_bg_std": round(static_bg_std, 4),
                "moving_dust_std": round(moving_dust_std, 4),
                "snr_dust_vs_bg": round(snr, 4),
                "mean_clean_peak_q8": round(float(np.mean(peaks)) if peaks else 0.0, 1),
                "mean_sharpness": round(float(np.mean(sharp_ratios)) if sharp_ratios else 0.0, 3),
                "med_peak_to_nb": round(float(np.median(peak_to_nb)) if peak_to_nb else 0.0, 2),
            }
            exp3_rows.append(row)
            print(
                f"  {flt:14s} (L1={l1_norm:5.1f}) | Static_BG_Std={static_bg_std:.4f} | "
                f"Moving_Dust_Std={moving_dust_std:.4f} | SNR={snr:.4f} | "
                f"CleanPeak(Q8)={row['mean_clean_peak_q8']:8.1f} | Sharp={row['mean_sharpness']:.3f} | Peak/|NB|={row['med_peak_to_nb']:.2f}"
            )
    return exp3_rows


def main():
    f14, _ = load_frames(P_14, roi=(12, 12, 40, 40))
    f13, _ = load_frames(P_13, roi=(12, 12, 40, 40))

    e0 = run_exp0_2step_approx_update(f14, f13)
    e1 = run_exp1_square_wave_and_3x7_wobble(f14, f13)
    e2 = run_exp2_glass_b2s3_vs_bp3x7()
    e3 = run_exp3_lens_shading_and_dust_snr()

    with open(os.path.join(OUT_DIR, "study_summary.json"), "w", encoding="utf-8") as f:
        json.dump({"exp0": e0, "exp1": e1, "exp2": e2, "exp3": e3}, f, indent=2, ensure_ascii=False)
    print(f"\n[DONE] All study artifacts saved to: {OUT_DIR}")


if __name__ == "__main__":
    main()
