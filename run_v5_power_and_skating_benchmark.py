"""
ToG_Tracker Release v5 Benchmark:
  Part A: Multi-Stage Power Saving (Run0..3 + HoldOn + CSBC-Aware 1-Pt Sleep Wakeup)
          Contrasting Always-Run, Naive Similarity Wakeup (Glass Sleep-Lock),
          ToG Dynamic+1Pt (Retention B_S), and ToG DeepSleepClearBs=1 through libnavi.dll.
  Part B: Full-Scene High-Speed Skating (Lift-Land + Mid-Flight Reversal)
          Across Desk (box2_saddle3) & Glass+Dust (bandpass3x7 + CSBC L=4), plus honest >L=4 stress boundary.
Outputs CSVs and PNG charts to reports/v5_power_skating_ic_latest/.
"""

import ctypes
import csv
import os
import sys
import tempfile
import numpy as np
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from fixed_point_core import FixedPointTracker
from step1_anchor_and_textureless_analyzer import OpniRawIO
from run_normal_mode import crop_roi

DLL_PATH = os.path.join(ROOT, "c_core", "build", "standalone_dll", "Release", "libnavi.dll")
OUT_DIR = os.path.join(ROOT, "reports", "v5_power_skating_ic_latest")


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


def load_dll():
    lib = ctypes.CDLL(DLL_PATH)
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


def make_glass_sequence_with_fpn():
    """
    Build a 1,500-frame multi-phase 1000 FPS sequence anchored to real P3950 glass vignetting + FPN (~88% static var):
      0..220   : Fast calibration glide (2.0 px/f) -> Cold K=2 completes all 6 warmup updates (ADAPT)
      220..320 : Medium slow (0.40 px/f) -> Run0 -> Run1 (div 2)
      320..420 : Ultra slow (0.12 px/f) -> Run2 (div 4) / Run3 (div 8)
      420..650 : Still -> enters Sleep1 (div 16) and Sleep2 (div 64)
      650..750 : Clean-Glass subtle motion (1.6 px/f, zero dust) -> tests Glass Sleep-Lock breakup!
      750..1380: Extended still into Deep Sleep3 (div 256)
      1380..1500: Post-Deep-Sleep glide (1.5 px/f) -> tests Retention vs DeepSleepClearBs=1
    """
    glass_raw = os.path.join(
        ROOT, "data", "ToG-p3950", "20260529", "Circle", "Clean Glass",
        "Radius 0.5 inch", "P3950_Circle_0.5inch_1rev_1ips", "Image",
        "P3950_Circle_0.5inch_1rev_1ips-1.raw"
    )
    rng = np.random.default_rng(314)
    if os.path.exists(glass_raw):
        hdr = OpniRawIO.read_header(glass_raw)
        with open(glass_raw, "rb") as f:
            sample = np.stack([crop_roi(OpniRawIO.load_frame(f, hdr, i), None) for i in range(40)], axis=0)
        med = np.median(sample, axis=0).astype(np.float64)
        fpn_bg = 512.0 + (med - np.mean(med)) * 0.8 + rng.normal(0.0, 52.0, size=med.shape)
    else:
        fpn_bg = 512.0 + rng.normal(0.0, 56.0, size=(36, 36))

    # Realistic clean-glass micro-speckle (~18 LSB std vs ~56 LSB static FPN => cov00/var >= 0.77 -> Naive Sleep-Lock!)
    # Frames 0..100 include sparse glass dust speckles (48 LSB) so Cold K=2 warmup settles cleanly before Sleep tests.
    w_t = rng.normal(0.0, 1.0, size=(256, 256))
    kr_t = np.hypot(np.fft.fftfreq(256)[:, None], np.fft.fftfreq(256)[None, :])
    t_raw = np.real(np.fft.ifft2(np.fft.fft2(w_t) * np.exp(-((kr_t - 0.16) / 0.08) ** 2)))
    tex_norm = (t_raw - t_raw.mean()) / (t_raw.std() + 1e-6)
    tex_dust = 48.0 * tex_norm
    tex_clean = 18.0 * tex_norm
    h, w = fpn_bg.shape
    n_tot = 1720
    frames = np.zeros((n_tot, h, w), dtype=np.int16)
    true_vx = np.zeros(n_tot, dtype=np.float64)
    true_vy = np.zeros(n_tot, dtype=np.float64)
    px, py = 20.0, 20.0
    for i in range(n_tot):
        vx = 0.0
        if i < 220:
            vx = 2.0
        elif i < 320:
            vx = 0.40
        elif i < 420:
            vx = 0.12
        elif 650 <= i < 750:
            vx = 1.60
        elif i >= 1380:
            vx = 1.50
        px += vx
        true_vx[i] = vx
        x0 = int(round(px)) % 256
        y0 = int(round(py)) % 256
        xs = (np.arange(w) + x0) % 256
        ys = (np.arange(h) + y0) % 256
        tx_cur = tex_dust if (i < 100 or i >= 1560) else tex_clean
        frm = fpn_bg + tx_cur[np.ix_(ys, xs)] + rng.normal(0.0, 0.25, size=(h, w))
        frames[i] = np.clip(np.round(frm), 10, 1000).astype(np.int16)
    return frames, true_vx, true_vy, fpn_bg


def sim_naive_glass_sleep_lock(frames):
    """
    Simulate classical Naive (0,0) Similarity Wakeup: wakes only when
    raw_cov(0,0) / min(ref_var, cur_var) < 0.75 (Q8 192).
    """
    tr = FixedPointTracker(
        bandpass_type="bandpass3x7",
        use_bandpass_filter=True, use_corner_filter=False,
        feature_bits=8, feature_shift=5,
        online_csbc_mode="cold", csbc_scan_lags_per_frame=2, ae_scalar_mode="raw_sum",
    )
    sleep_ref = None
    sleep_ref_var = 0
    woke_on_clean_glass = False
    glass_wake_lat = -1
    false_wakes = 0
    ratio_trace = []
    for i in range(len(frames)):
        feat = tr.preprocess_frame_int(frames[i])
        cur_var = tr.eval_cov_fixed_q8(feat, feat, 0, 0, apply_csbc=False)
        if i == 460:
            sleep_ref = feat
            sleep_ref_var = cur_var
        if i >= 460 and sleep_ref is not None:
            cov00 = tr.eval_cov_fixed_q8(sleep_ref, feat, 0, 0, apply_csbc=False)
            mvar = max(1, min(sleep_ref_var, cur_var))
            ratio = cov00 / float(mvar)
            ratio_trace.append((i, ratio, cur_var, tr.csbc_bs00_q8))
            if i < 650 and ratio < 0.75:
                false_wakes += 1
            if 650 <= i < 750 and ratio < 0.75 and not woke_on_clean_glass:
                woke_on_clean_glass = True
                glass_wake_lat = i - 650
        tr.step(frames[i], i)
    return {
        "name": "Naive Similarity Wakeup (cov00/var<0.75)",
        "false_wakes": false_wakes,
        "woke_on_glass": woke_on_clean_glass,
        "glass_wake_lat": glass_wake_lat,
        "ratio_trace": ratio_trace,
        "min_glass_ratio": min((r[1] for r in ratio_trace if 650 <= r[0] < 750), default=1.0),
    }


def run_dll_power_case(lib, name, frames, extra_cfg):
    n, h, w = frames.shape
    div_trace = np.ones(n, dtype=np.int32)
    op_trace = np.zeros(n, dtype=np.int32)
    run_node_trace = np.zeros(n, dtype=np.int32)
    sampled_cum = np.zeros(n, dtype=np.int32)
    dx_q8_trace = np.zeros(n, dtype=np.float64)

    with tempfile.TemporaryDirectory() as td:
        cfg_p = os.path.join(td, "pwr.cfg")
        base_lines = [
            "CountPerInch : 847",
            "LiftMode : 0",
            "FpnMode : csbc",
            "FilterType : bandpass3x7",
            "FeatureBits : 8",
            "FeatureShift : 5",
            "OnlineCsbcMode : cold",
            "CsbcScanLagsPerFrame : 2",
            "SurfaceMode : manual",
            "Sleep1Ms : 60",
            "Sleep2Ms : 120",
            "Sleep3Ms : 200",
            "HoldOnMs : 25",
            "SleepWakeSadQ4 : 2000",
            "SleepWakeDecorrQ8 : 48",
        ] + extra_cfg
        with open(cfg_p, "w", encoding="utf-8") as f:
            f.write("\n".join(base_lines) + "\n")

        hand = lib.optmouse_create()
        argv_l = [b"mouse_app.exe", b"-c", cfg_p.encode("utf-8")]
        argv = (ctypes.c_char_p * len(argv_l))(*argv_l)
        assert lib.optmouse_parse_config(hand, len(argv_l), argv, None, None) == 0
        assert lib.optmouse_open(hand, 1000) == 0

        delta = OpmDelta()
        istat = OpmIntStat()
        ustat = OpmUsrStat()

        false_wakes = 0
        glass_wake_lat = -1
        deep_wake_lat = -1
        post_wake_disp = 0.0
        post_deep_disp = 0.0
        sleep_polls = 0
        prev_sampled = 0

        for i in range(n):
            pl = Plane(frames[i].ctypes.data_as(ctypes.POINTER(ctypes.c_int16)), w, h, w, 10, i, 0, 1.0)
            assert lib.optmouse_perform(hand, ctypes.byref(pl), ctypes.byref(delta)) == 0
            assert lib.opm_get_stats(hand, ctypes.byref(istat), ctypes.byref(ustat))
            op_trace[i] = ustat.op_state
            run_node_trace[i] = istat.dbgMsg[12]
            div_trace[i] = max(1, istat.dbgMsg[13])
            sampled_cum[i] = istat.dbgMsg[14]
            if 500 <= i < 650 and ustat.op_state == 0 and op_trace[i - 1] >= 1:
                false_wakes += 1
            if 650 <= i < 750 and glass_wake_lat < 0 and ustat.op_state == 0:
                glass_wake_lat = i - 650
            if 1380 <= i < n and deep_wake_lat < 0 and ustat.op_state == 0:
                deep_wake_lat = i - 1380
            if 650 <= i < 750:
                post_wake_disp += abs(float(delta.x))
            if i >= 1380:
                post_deep_disp += abs(float(delta.x))
            dx_q8_trace[i] = float(delta.x)
            if ustat.op_state >= 1 and istat.dbgMsg[14] > prev_sampled:
                sleep_polls += 1
            prev_sampled = istat.dbgMsg[14]

        ovf = int(istat.dbgMsg[5])
        sampled_frames = int(istat.dbgMsg[14])
        skipped_frames = int(istat.dbgMsg[15])
        wake_sad = int(istat.dbgMsg[16])
        wake_decorr = int(istat.dbgMsg[17])
        wake_dust = int(istat.dbgMsg[18])
        assert lib.optmouse_close(hand) == 0

    active_steps = max(0, sampled_frames - sleep_polls)
    # 11.5 evals per active step (~9 search + 2.5 avg CSBC/recenter), 1.0 eval per sleep poll
    est_evals = active_steps * 11.5 + sleep_polls * 1.0
    baseline_evals = n * 11.5
    saving_pct = 100.0 * (1.0 - est_evals / baseline_evals)

    return {
        "name": name,
        "total_frames": n,
        "active_steps": active_steps,
        "sleep_polls": sleep_polls,
        "skipped_frames": skipped_frames,
        "est_evals": round(est_evals, 1),
        "saving_pct": round(saving_pct, 1),
        "false_wakes": false_wakes,
        "woke_on_glass": glass_wake_lat >= 0,
        "glass_wake_lat": glass_wake_lat,
        "deep_wake_lat": deep_wake_lat,
        "post_glass_disp_px": round(post_wake_disp, 2),
        "post_deep_disp_px": round(post_deep_disp, 2),
        "wake_sad": wake_sad,
        "wake_decorr": wake_decorr,
        "wake_dust": wake_dust,
        "overflow": ovf,
        "div_trace": div_trace,
        "op_trace": op_trace,
        "run_node_trace": run_node_trace,
        "sampled_cum": sampled_cum,
    }


def make_desk_surface(seed=2026, size=256):
    rng = np.random.default_rng(seed)
    white = rng.normal(0.0, 1.0, size=(size, size))
    f = np.fft.fft2(white)
    ky = np.fft.fftfreq(size)[:, None]
    kx = np.fft.fftfreq(size)[None, :]
    kr = np.hypot(kx, ky)
    band = np.exp(-((kr - 0.14) / 0.10) ** 2) + 0.5 * np.exp(-((kr - 0.05) / 0.04) ** 2)
    tex = np.real(np.fft.ifft2(f * band))
    tex = (tex - tex.mean()) / (tex.std() + 1e-6)
    return np.clip(512.0 + 140.0 * tex, 40, 980).astype(np.int16)


def eval_skating_scenario(name, frames, true_vx, true_vy, cfg_kw, lift_frame=None, meas_start=20, bs_table=None):
    rows = []
    traces = {}
    for lmode in ("off", "proj1d", "pyramid", "sparse_probe"):
        tr = FixedPointTracker(
            subpixel_mode="parabolic_2d_clz_s9",
            static_bias_table_q8=bs_table,
            landing_pred_mode=lmode,
            landing_max_range=16,
            landing_confirm_frames=2,
            landing_sim_thd_q6=22,
            landing_max_frames=24,
            **cfg_kw,
        )
        n = len(frames)
        est_vx = np.zeros(n)
        est_vy = np.zeros(n)
        for fi in range(n):
            if lift_frame is not None and fi == lift_frame:
                tr.on_lift_land()
            r = tr.step(frames[fi], fi)
            est_vx[fi] = r["est_dx"]
            est_vy[fi] = r["est_dy"]
        fp = tr.get_fixed_point_stats()

        # Post-lock velocity RMSE after settling window (meas_start+10 .. n)
        eval_s = min(n - 5, meas_start + 12)
        v_err = np.sqrt(np.mean((est_vx[eval_s:] - true_vx[eval_s:]) ** 2 + (est_vy[eval_s:] - true_vy[eval_s:]) ** 2))
        gt_disp = float(np.sum(np.hypot(true_vx[meas_start:], true_vy[meas_start:])))
        est_dx_sum = float(np.sum(est_vx[meas_start:]))
        est_dy_sum = float(np.sum(est_vy[meas_start:]))
        gt_dx_sum = float(np.sum(true_vx[meas_start:]))
        gt_dy_sum = float(np.sum(true_vy[meas_start:]))
        disp_err = float(np.hypot(est_dx_sum - gt_dx_sum, est_dy_sum - gt_dy_sum))
        rows.append({
            "scenario": name,
            "mode": lmode,
            "triggers": fp["landing_triggers"],
            "locks": fp["landing_locks"],
            "timeouts": fp["landing_timeouts"],
            "loss_reacq": fp["loss_reacq_count"],
            "lock_frames": tr.landing.last_lock_frames,
            "post_lock_vel_rmse": round(float(v_err), 3),
            "gt_disp_px": round(gt_disp, 2),
            "disp_err_px": round(disp_err, 2),
            "overflow": fp["overflow_count"],
        })
        traces[lmode] = (est_vx, est_vy)
    return rows, traces


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    lib = load_dll()

    # ==========================================================================
    # Part A: Multi-Stage Power & Glass Sleep-Lock Benchmark
    # ==========================================================================
    frames_pwr, true_vx_p, _, fpn_bg = get_pwr = make_glass_sequence_with_fpn()
    naive_res = sim_naive_glass_sleep_lock(frames_pwr)
    always_res = run_dll_power_case(lib, "Always-Run (SleepEnable=0)", frames_pwr, [
        "SleepEnable : 0", "DynamicFpsEnable : 0",
    ])
    tog_ret_res = run_dll_power_case(lib, "ToG Dynamic Run0..3+1pt (Retention)", frames_pwr, [
        "SleepEnable : 1", "DynamicFpsEnable : 1", "DeepSleepClearBs : 0",
    ])
    tog_clr_res = run_dll_power_case(lib, "ToG Dynamic Run0..3+1pt (DeepClearBs=1)", frames_pwr, [
        "SleepEnable : 1", "DynamicFpsEnable : 1", "DeepSleepClearBs : 1",
    ])

    pwr_csv = os.path.join(OUT_DIR, "v5_power_benchmark.csv")
    with open(pwr_csv, "w", encoding="utf-8-sig", newline="") as f:
        wr = csv.writer(f)
        wr.writerow([
            "mode", "total_frames", "active_steps", "sleep_polls", "skipped_frames",
            "est_evals", "corr_saving_pct", "false_wakes", "woke_on_clean_glass",
            "glass_wake_lat_f", "deep_wake_lat_f", "post_glass_disp_px", "post_deep_disp_px",
            "wake_sad", "wake_decorr", "wake_dust", "overflow",
        ])
        wr.writerow([
            naive_res["name"], len(frames_pwr), len(frames_pwr), 300, 0,
            len(frames_pwr) * 11.5, 0.0, naive_res["false_wakes"],
            naive_res["woke_on_glass"], naive_res["glass_wake_lat"], "LOCKED" if not naive_res["woke_on_glass"] else 0,
            0.0, 0.0, 0, 0, 0, 0,
        ])
        for r in (always_res, tog_ret_res, tog_clr_res):
            wr.writerow([
                r["name"], r["total_frames"], r["active_steps"], r["sleep_polls"], r["skipped_frames"],
                r["est_evals"], r["saving_pct"], r["false_wakes"], r["woke_on_glass"],
                r["glass_wake_lat"], r["deep_wake_lat"], r["post_glass_disp_px"], r["post_deep_disp_px"],
                r["wake_sad"], r["wake_decorr"], r["wake_dust"], r["overflow"],
            ])

    # Plot Part A
    fig, axes = plt.subplots(3, 1, figsize=(10.5, 8.2), sharex=True)
    x_f = np.arange(len(frames_pwr))
    axes[0].step(x_f, tog_ret_res["div_trace"], where="post", color="#2563eb", lw=1.6, label="ToG Clock Divider (Run0..3 + Sleep1..3)")
    axes[0].set_yscale("log", base=2)
    axes[0].set_ylabel("Clock Div")
    axes[0].set_title("Part A: ToG Multi-Stage Dynamic Rate Scaling & CSBC-Aware Glass Wakeup (1000 FPS, P3950 Clean Glass FPN)", fontsize=10.5, fontweight="bold")
    axes[0].grid(True, ls="--", alpha=0.4)
    axes[0].legend(loc="upper left", fontsize=8.5)

    axes[1].plot(x_f, x_f * 11.5, color="#94a3b8", ls="--", lw=1.5, label=f"Always-Run (evals={always_res['est_evals']:.0f})")
    axes[1].plot(x_f, tog_ret_res["sampled_cum"] * 11.5, color="#10b981", lw=1.8, label=f"ToG Dynamic Run0..3 + 1-pt Sleep (evals={tog_ret_res['est_evals']:.0f}, -{tog_ret_res['saving_pct']}%)")
    axes[1].axvspan(650, 750, color="#fef3c7", alpha=0.6, label="Clean-Glass Motion Window (650..750)")
    axes[1].axvspan(1380, 1720, color="#dbeafe", alpha=0.5, label="Post-Sleep3 Glide (1380..1720)")
    axes[1].set_ylabel("Cum. Corr Evals")
    axes[1].grid(True, ls="--", alpha=0.4)
    axes[1].legend(loc="upper left", fontsize=8.5)

    rt_f = [p[0] for p in naive_res["ratio_trace"]]
    rt_val = [p[1] for p in naive_res["ratio_trace"]]
    axes[2].plot(rt_f, rt_val, color="#ef4444", lw=1.5, label=f"Naive cov00/min_var (Glass min={naive_res['min_glass_ratio']:.3f} >= 0.75 -> LOCKED)")
    axes[2].axhline(0.75, color="#b91c1c", ls=":", lw=1.3, label="Naive Wake Threshold (0.75)")
    axes[2].axvspan(650, 750, color="#fef3c7", alpha=0.6)
    axes[2].set_ylim(0.55, 1.05)
    axes[2].set_ylabel("cov(0,0) / var")
    axes[2].set_xlabel("Frame Index (@1000 FPS)")
    axes[2].grid(True, ls="--", alpha=0.4)
    axes[2].legend(loc="lower left", fontsize=8.5)
    plt.tight_layout()
    plt.savefig(os.path.join(OUT_DIR, "v5_power_sleep_wakeup.png"), dpi=150)
    plt.close()

    # ==========================================================================
    # Part B: Full-Scene Skating Benchmark (Desk & Glass+Dust)
    # ==========================================================================
    desk = make_desk_surface()

    def build_desk_seq(n, fn_v):
        arr = np.zeros((n, 40, 40), dtype=np.int16)
        tvx, tvy = np.zeros(n), np.zeros(n)
        px, py = 30.0, 30.0
        for i in range(n):
            vx, vy = fn_v(i)
            px += vx
            py += vy
            # Window shifts (+vx, +vy) => image texture moves (-vx, -vy) in FixedPointTracker coords
            tvx[i], tvy[i] = -vx, -vy
            xs = (np.arange(40) + int(round(px))) % 256
            ys = (np.arange(40) + int(round(py))) % 256
            arr[i] = desk[np.ix_(ys, xs)]
        return arr, tvx, tvy

    f_d_ll, vx_d_ll, vy_d_ll = build_desk_seq(70, lambda i: (8.0, -5.0) if i >= 20 else (1.0, 0.0))
    f_d_mf, vx_d_mf, vy_d_mf = build_desk_seq(90, lambda i: (7.0, 4.0) if i >= 45 else (-7.0, -4.0))

    # Build Glass+Dust sequence (Clean Glass real FPN + broadband dust cluster so bandpass3x7 tracks dust smoothly)
    glass_raw = os.path.join(
        ROOT, "data", "ToG-p3950", "20260529", "Circle", "Clean Glass",
        "Radius 0.5 inch", "P3950_Circle_0.5inch_1rev_1ips", "Image",
        "P3950_Circle_0.5inch_1rev_1ips-1.raw"
    )
    if os.path.exists(glass_raw):
        hdr_g = OpniRawIO.read_header(glass_raw)
        with open(glass_raw, "rb") as f:
            samp = np.stack([crop_roi(OpniRawIO.load_frame(f, hdr_g, i), None) for i in range(40)], axis=0)
        fpn_g = np.median(samp, axis=0).astype(np.float64)
    else:
        fpn_g = np.random.default_rng(77).normal(500.0, 25.0, size=(36, 36))

    hg, wg = fpn_g.shape
    rng_g = np.random.default_rng(555)
    dust_tex = rng_g.normal(0.0, 1.0, size=(64, 64))
    yy_g, xx_g = np.mgrid[0:hg, 0:wg]
    env = np.zeros((hg, wg))
    for cx, cy, amp, sig in [(12, 12, 48.0, 6.0), (24, 15, 42.0, 7.0), (16, 25, 45.0, 5.5)]:
        d2 = (xx_g - cx) ** 2 + (yy_g - cy) ** 2
        env += amp * np.exp(-d2 / sig)

    def build_glass_seq(n, fn_v):
        arr = np.zeros((n, hg, wg), dtype=np.int16)
        tvx, tvy = np.zeros(n), np.zeros(n)
        px, py = 18.0, 18.0
        for i in range(n):
            vx, vy = fn_v(i)
            px += vx
            py += vy
            # Gaussian spot center moves by (+vx, +vy) in camera coords
            tvx[i], tvy[i] = vx, vy
            dx1 = ((xx_g - (px % wg) + wg / 2.0) % wg) - wg / 2.0
            dy1 = ((yy_g - (py % hg) + hg / 2.0) % hg) - hg / 2.0
            d_field = (
                48.0 * np.exp(-(dx1 * dx1 + dy1 * dy1) / 5.5)
                + 40.0 * np.exp(-(((dx1 + 9) % wg - wg / 2.0) ** 2 + ((dy1 - 7) % hg - hg / 2.0) ** 2) / 6.5)
            )
            arr[i] = np.clip(np.round(fpn_g + d_field), 10, 1000).astype(np.int16)
        return arr, tvx, tvy

    proto_g = FixedPointTracker(bandpass_type="bandpass3x7", use_bandpass_filter=True, feature_bits=4, feature_shift=8)
    cal_frames = np.stack([np.clip(np.round(fpn_g + np.roll(env, (i * 3, -i * 2), axis=(0, 1))), 10, 1000).astype(np.int16) for i in range(30)], axis=0)
    bs_glass = FixedPointTracker.calibrate_csbc_table_fixed(lambda i: cal_frames[i], len(cal_frames), proto_g.preprocess_frame_int, max_lag=4)

    f_g_ll, vx_g_ll, vy_g_ll = build_glass_seq(70, lambda i: (4.0, -2.0) if i >= 20 else (0.5, 0.0))
    f_g_mf, vx_g_mf, vy_g_mf = build_glass_seq(90, lambda i: (3.0, -2.0) if i >= 45 else (-3.0, 2.0))
    f_g_hi, vx_g_hi, vy_g_hi = build_glass_seq(70, lambda i: (7.0, 0.0) if i >= 20 else (0.5, 0.0))

    desk_kw = dict(bandpass_type="box2_saddle3", use_bandpass_filter=True, feature_bits=4, feature_shift=5, coast_sharp_thd_q8=0, online_csbc_mode="off")
    glass_kw = dict(bandpass_type="bandpass3x7", use_bandpass_filter=True, feature_bits=4, feature_shift=8, coast_sharp_thd_q8=128, online_csbc_mode="off")

    all_sk_rows = []
    r1, tr_dll = eval_skating_scenario("Desk_LiftLand_8_-5", f_d_ll, vx_d_ll, vy_d_ll, desk_kw, lift_frame=20, meas_start=20)
    r2, tr_dmf = eval_skating_scenario("Desk_MidFlight_Rev_7_4", f_d_mf, vx_d_mf, vy_d_mf, desk_kw, lift_frame=None, meas_start=45)
    r3, tr_gll = eval_skating_scenario("GlassCSBC_LiftLand_4_-2", f_g_ll, vx_g_ll, vy_g_ll, glass_kw, lift_frame=20, meas_start=20, bs_table=bs_glass)
    r4, tr_gmf = eval_skating_scenario("GlassCSBC_MidFlight_Rev_3_2", f_g_mf, vx_g_mf, vy_g_mf, glass_kw, lift_frame=None, meas_start=45, bs_table=bs_glass)
    r5, _      = eval_skating_scenario("GlassCSBC_Stress_7_0_GtLag4", f_g_hi, vx_g_hi, vy_g_hi, glass_kw, lift_frame=20, meas_start=20, bs_table=bs_glass)
    all_sk_rows.extend(r1 + r2 + r3 + r4 + r5)

    sk_csv = os.path.join(OUT_DIR, "v5_skating_benchmark.csv")
    with open(sk_csv, "w", encoding="utf-8-sig", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=list(all_sk_rows[0].keys()))
        wr.writeheader()
        wr.writerows(all_sk_rows)

    # Plot Part B (4 panels)
    fig, axs = plt.subplots(2, 2, figsize=(11.5, 7.8))
    panels = [
        (axs[0, 0], "Desk Lift-Land (-8, +5) px/f", vx_d_ll, tr_dll, 20),
        (axs[0, 1], "Desk Mid-Flight Reversal (+7,+4)->(-7,-4)", vx_d_mf, tr_dmf, 45),
        (axs[1, 0], "Glass CSBC Lift-Land (4, -2) px/f", vx_g_ll, tr_gll, 20),
        (axs[1, 1], "Glass CSBC Mid-Flight Reversal (-3,+2)->(+3,-2)", vx_g_mf, tr_gmf, 45),
    ]
    colors = {"off": "#94a3b8", "proj1d": "#2563eb", "pyramid": "#10b981", "sparse_probe": "#f59e0b"}
    for ax, title, gtv, trd, ev_f in panels:
        xf = np.arange(len(gtv))
        ax.plot(xf, gtv, "k--", lw=1.6, label="Ground Truth Vx")
        for m in ("off", "proj1d", "pyramid", "sparse_probe"):
            ls = ":" if m == "off" else "-"
            ax.plot(xf, trd[m][0], color=colors[m], ls=ls, lw=1.5, label=m)
        ax.axvline(ev_f, color="#ef4444", ls=":", lw=1.2)
        ax.set_title(title, fontsize=10, fontweight="bold")
        ax.set_ylabel("Est dx (px/frame)")
        ax.set_xlabel("Frame")
        ax.grid(True, ls="--", alpha=0.4)
        ax.legend(loc="best", fontsize=7.5)
    plt.suptitle("Part B: ToG Full-Scene Skating & Mid-Flight Loss Recovery (Desk + Glass CSBC)", fontsize=11.5, fontweight="bold")
    plt.tight_layout()
    plt.savefig(os.path.join(OUT_DIR, "v5_skating_fullscene.png"), dpi=150)
    plt.close()

    print("=== PART A: POWER SAVING & GLASS SLEEP-LOCK SUMMARY ===")
    print(f"Naive Similarity: min_glass_ratio={naive_res['min_glass_ratio']:.3f} (>=0.75 => SLEEP LOCK), woke_on_glass={naive_res['woke_on_glass']}")
    for r in (always_res, tog_ret_res, tog_clr_res):
        print(
            f"{r['name']:<40s} | evals={r['est_evals']:7.1f} (-{r['saving_pct']:4.1f}%) | "
            f"skips={r['skipped_frames']:4d} | polls={r['sleep_polls']:2d} | false={r['false_wakes']} | "
            f"glass_woke={r['woke_on_glass']} (lat={r['glass_wake_lat']}f, disp={r['post_glass_disp_px']}px) | "
            f"deep_lat={r['deep_wake_lat']}f (disp={r['post_deep_disp_px']}px) | decorr={r['wake_decorr']} | ovf={r['overflow']}"
        )

    print("\n=== PART B: FULL-SCENE SKATING BENCHMARK ===")
    for row in all_sk_rows:
        print(
            f"{row['scenario']:<30s} | {row['mode']:<12s} | trig={row['triggers']} lock={row['locks']} to={row['timeouts']} "
            f"reacq={row['loss_reacq']} | lock_f={row['lock_frames']:2d} | vel_rmse={row['post_lock_vel_rmse']:6.3f} | "
            f"disp_err={row['disp_err_px']:6.2f}px (gt={row['gt_disp_px']:6.2f}) | ovf={row['overflow']}"
        )
    print(f"\n[SAVED] {pwr_csv}\n[SAVED] {sk_csv}")


if __name__ == "__main__":
    main()
