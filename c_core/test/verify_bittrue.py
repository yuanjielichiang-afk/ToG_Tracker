"""
Python vs C99 Bit-True Verification Harness for ToG_Tracker/c_core.
Runs multiple real datasets & operating modes through both Python FixedPointTracker
and C99 test_bittrue.exe, asserting 0 bit mismatch and Overflow == 0 on every frame.
"""

import os
import sys
import subprocess
import tempfile
import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)

from step1_anchor_and_textureless_analyzer import OpniRawIO
from run_normal_mode import crop_roi
from fixed_point_core import FixedPointTracker

CSBC_STATE_MAP = {
    "OFF": 0,
    "COLD_WARMUP": 1,
    "ADAPT": 2,
    "FROZEN": 3,
    "INIT_CALIB": 4,
    "TL_ADAPT": 5,
}
SURF_MAP = {"glass": 0, "desk": 1}


def load_roi_frames(raw_path, max_frames, roi=None):
    hdr = OpniRawIO.read_header(raw_path)
    w, h = hdr["width"], hdr["height"]
    if roi is None and (h == 64 and w == 64):
        roi = (12, 12, 40, 40)
    n_load = min(max_frames, hdr["num_frames"])
    out = []
    with open(raw_path, "rb") as f:
        for i in range(n_load):
            fr = crop_roi(OpniRawIO.load_frame(f, hdr, i), roi)
            if fr is None:
                break
            out.append(fr)
    return np.ascontiguousarray(np.stack(out, axis=0), dtype=np.int16)


def run_case(exe_path, name, frames, cfg_dict, use_offline_csbc=False, lift_frame=None):
    n, h, w = frames.shape
    with tempfile.TemporaryDirectory() as td:
        raw_bin = os.path.join(td, "frames.bin")
        cfg_file = os.path.join(td, "case.cfg")
        gold_csv = os.path.join(td, "golden.csv")
        bs_csv = os.path.join(td, "bs.csv")

        frames.tofile(raw_bin)
        with open(cfg_file, "w", encoding="utf-8") as f:
            for k, v in cfg_dict.items():
                f.write(f"{k} : {v}\n")

        # Build matching Python FixedPointTracker
        flt = cfg_dict.get("FilterType", "bandpass3x7").lower()
        use_corner = (flt == "corner3x3")
        use_bp = not use_corner
        fpn_mode = cfg_dict.get("FpnMode", "csbc").lower()
        online_mode = cfg_dict.get("OnlineCsbcMode", "off").lower()

        bs_table = None
        bg_cal = 0
        if use_offline_csbc and fpn_mode == "csbc":
            tmp_tr = FixedPointTracker(
                use_corner_filter=use_corner,
                use_bandpass_filter=use_bp,
                bandpass_type=flt,
                feature_bits=int(cfg_dict["FeatureBits"]),
                feature_shift=int(cfg_dict["FeatureShift"]),
            )
            bs_table, bg_cal = FixedPointTracker.calibrate_csbc_table_fixed(
                lambda i: frames[i], n, tmp_tr.preprocess_frame_int,
                max_lag=4, zero_mean_cov=True, return_bg_cal=True
            )
            with open(bs_csv, "w", encoding="utf-8") as bf:
                for row in bs_table:
                    bf.write(",".join(str(int(v)) for v in row) + "\n")

        tr = FixedPointTracker(
            search_radius=int(cfg_dict.get("SearchRadius", 1)),
            subpixel_scale=32,
            keyframe_dist=float(cfg_dict.get("KeyframeDist", 2.5)),
            use_corner_filter=use_corner,
            corner_flat_bias=int(cfg_dict.get("CornerFlatBias", 2)),
            use_bandpass_filter=use_bp,
            bandpass_type=flt,
            feature_bits=int(cfg_dict["FeatureBits"]),
            feature_shift=int(cfg_dict["FeatureShift"]),
            subpixel_mode=cfg_dict.get("SubpixelMode", "parabolic_2d_decomp"),
            zero_mean_cov=True,
            max_phys_v=float(cfg_dict.get("MaxPhysV", 4.0)),
            max_accel=float(cfg_dict.get("MaxAccel", 4.0)),
            coast_decay_interval=int(cfg_dict.get("CoastDecayInterval", 0)),
            coast_sharp_thd_q8=int(cfg_dict.get("CoastSharpThdQ8", 128)),
            coast_exit_cnt=int(cfg_dict.get("CoastExitCount", 1)),
            static_bias_table_q8=bs_table,
            ae_scalar_mode=cfg_dict.get("AeScalarMode", "raw_sum"),
            bg_cal_level=bg_cal if bg_cal > 0 else None,
            online_csbc_mode=online_mode,
            csbc_decorr_px=float(cfg_dict.get("CsbcDecorrPx", 24.0)),
            csbc_adapt_shift=int(cfg_dict.get("CsbcAdaptShift", 6)),
            csbc_warmup_min=int(cfg_dict.get("CsbcWarmupMin", 6)),
            csbc_scan_lags_per_frame=int(cfg_dict.get("CsbcScanLagsPerFrame", 2)),
            zero_anchor_init_samples=int(cfg_dict.get("ZeroAnchorInitSamples", 1)),
            surface_mode=cfg_dict.get("SurfaceMode", "manual"),
            initial_surface=cfg_dict.get("InitialSurface", "glass"),
            desk_enter_var_q8=int(cfg_dict.get("DeskEnterVarQ8", 350000)),
            desk_enter_min_quad_act=int(cfg_dict.get("DeskEnterMinQuadAct", 140)),
            glass_enter_core_e=int(cfg_dict.get("GlassEnterCoreE", 6000)),
            surface_debounce=int(cfg_dict.get("SurfaceDebounce", 24)),
            sup_jtr_mode=int(cfg_dict.get("SupJtrMode", 0)),
            hyster_mode=int(cfg_dict.get("HysterMode", 0)),
            landing_pred_mode=cfg_dict.get("LandingPredMode", "off"),
            landing_max_range=int(cfg_dict.get("LandingMaxRange", 16)),
            landing_confirm_frames=int(cfg_dict.get("LandingConfirmFrames", 2)),
            landing_sim_thd_q6=int(cfg_dict.get("LandingSimThdQ6", 22)),
            landing_max_frames=int(cfg_dict.get("LandingMaxFrames", 24)),
        )

        with open(gold_csv, "w", encoding="utf-8") as gf:
            gf.write("frame,dx_q8,dy_q8,gx_q8,gy_q8,score,kf,surf,csbc\n")
            prev_gx, prev_gy = 0, 0
            for idx in range(n):
                if lift_frame is not None and idx == int(lift_frame):
                    tr.on_lift_land()
                r = tr.step(frames[idx], idx)
                gx = int(tr.out_global_x_q8)
                gy = int(tr.out_global_y_q8)
                dx = gx - prev_gx
                dy = gy - prev_gy
                prev_gx, prev_gy = gx, gy
                gf.write(
                    f"{idx},{dx},{dy},{gx},{gy},{int(r['score'])},"
                    f"{1 if r['kf_updated'] else 0},{SURF_MAP[tr.active_surface]},"
                    f"{CSBC_STATE_MAP[tr.csbc_state]}\n"
                )

        cmd = [
            exe_path,
            "--cfg", cfg_file,
            "--raw-bin", raw_bin,
            "--width", str(w),
            "--height", str(h),
            "--frames", str(n),
            "--golden-csv", gold_csv,
        ]
        if bs_table is not None:
            cmd += ["--bs-csv", bs_csv, "--bg-cal", str(bg_cal)]
        if lift_frame is not None:
            cmd += ["--lift-frame", str(int(lift_frame))]

        proc = subprocess.run(cmd, capture_output=True, text=True)
        print(f"=== CASE: {name} ({n} frames, {w}x{h}) ===")
        if proc.stdout.strip():
            print(" ", proc.stdout.strip())
        if proc.stderr.strip():
            print(" ", proc.stderr.strip())
        return proc.returncode == 0


def main():
    exe_path = os.path.join(ROOT, "c_core", "build", "Release", "test_bittrue.exe")
    if not os.path.exists(exe_path):
        print(f"[ERROR] Missing executable: {exe_path}")
        return 1

    # Locate datasets
    glass_1ips = os.path.join(
        ROOT, "data", "ToG-p3950", "20260529", "Circle", "Clean Glass",
        "Radius 0.5 inch", "P3950_Circle_0.5inch_1rev_1ips", "Image",
        "P3950_Circle_0.5inch_1rev_1ips-1.raw"
    )
    mp_14 = r"C:\Data\鋸齒不對稱\14_鋸齒不對稱(白鼠墊NG).raw"
    if not os.path.exists(mp_14):
        mp_14 = os.path.join(
            ROOT, "data", "leoDATA_FAMS", "Triangle", "Triangle_45deg",
            "Triangle_QCK_LensP_1inch_45deg_5ips-2.raw"
        )
    leo_glass = os.path.join(
        ROOT, "data", "leoDATA_FAMS", "FAMS_GLASS", "FAMS_Glass_Circle_1.4inch_4ips.raw"
    )

    all_ok = True

    if os.path.exists(glass_1ips):
        f_glass = load_roi_frames(glass_1ips, max_frames=2000)
        # Case 1: ToG 4b>>8 + Online Cold K=2 + AE=raw_sum + parabolic_2d_decomp
        all_ok &= run_case(exe_path, "ToG_4b8_ColdK2_Decomp_Glass", f_glass, {
            "FpnMode": "csbc", "FilterType": "bandpass3x7", "FeatureBits": 4, "FeatureShift": 8,
            "SubpixelMode": "parabolic_2d_decomp", "CoastSharpThdQ8": 128, "CoastExitCount": 1,
            "AeScalarMode": "raw_sum", "OnlineCsbcMode": "cold", "CsbcScanLagsPerFrame": 2,
            "SurfaceMode": "manual", "SupJtrMode": 1, "HysterMode": 2,
        })
        # Case 2: ToG 8b>>5 + Offline CSBC + parabolic_2d (CLZ S13)
        all_ok &= run_case(exe_path, "ToG_8b5_OfflineCSBC_CLZ_Glass", f_glass, {
            "FpnMode": "csbc", "FilterType": "bandpass3x7", "FeatureBits": 8, "FeatureShift": 5,
            "SubpixelMode": "parabolic_2d", "CoastSharpThdQ8": 128, "CoastExitCount": 1,
            "AeScalarMode": "raw_sum", "OnlineCsbcMode": "off", "CsbcScanLagsPerFrame": 0,
            "SurfaceMode": "manual",
        }, use_offline_csbc=True)
        # Case 3: Plan B zero_anchor_cold + K=2
        all_ok &= run_case(exe_path, "ToG_4b8_ZeroAnchorCold_K2", f_glass, {
            "FpnMode": "csbc", "FilterType": "bandpass3x7", "FeatureBits": 4, "FeatureShift": 8,
            "SubpixelMode": "parabolic_2d_decomp", "CoastSharpThdQ8": 128, "CoastExitCount": 1,
            "AeScalarMode": "raw_sum", "OnlineCsbcMode": "zero_anchor_cold", "CsbcScanLagsPerFrame": 2,
            "SurfaceMode": "manual",
        })
        # Case 3b: v3 5 new 0-mul filters on Glass (4b + Online Cold K=2 + CLZ S9)
        for cname, flt, fsh in [
            ("v3_bp3x7r0_4b7_ColdK2_Glass", "bandpass3x7_r0", 7),
            ("v3_box2lap4_4b4_ColdK2_Glass", "box2_lap4", 4),
            ("v3_box2lap8_4b5_ColdK2_Glass", "box2_lap8", 5),
            ("v3_dog5x5zn_4b5_ColdK2_Glass", "dog5x5_zn", 5),
            ("v3_widedog5_4b6_ColdK2_Glass", "wide_dog5x5", 6),
        ]:
            all_ok &= run_case(exe_path, cname, f_glass[:1000], {
                "FpnMode": "csbc", "FilterType": flt, "FeatureBits": 4, "FeatureShift": fsh,
                "SubpixelMode": "parabolic_2d_clz_s9", "CoastSharpThdQ8": 128, "CoastExitCount": 1,
                "AeScalarMode": "raw_sum", "OnlineCsbcMode": "cold", "CsbcScanLagsPerFrame": 2,
                "SurfaceMode": "manual",
            })
        # Case 3c: v4 mini_anchor_cold K=2 & lifecycle_0a K=2 (with mid-run Lift->Land at f=600)
        all_ok &= run_case(exe_path, "v4_MiniAnchorCold_K2_Glass", f_glass, {
            "FpnMode": "csbc", "FilterType": "bandpass3x7", "FeatureBits": 4, "FeatureShift": 8,
            "SubpixelMode": "parabolic_2d_clz_s9", "CoastSharpThdQ8": 128, "CoastExitCount": 1,
            "AeScalarMode": "raw_sum", "OnlineCsbcMode": "mini_anchor_cold", "CsbcScanLagsPerFrame": 2,
            "SurfaceMode": "manual",
        })
        all_ok &= run_case(exe_path, "v4_Lifecycle0A_K2_Lift600_Glass", f_glass, {
            "FpnMode": "csbc", "FilterType": "bandpass3x7", "FeatureBits": 4, "FeatureShift": 8,
            "SubpixelMode": "parabolic_2d_clz_s9", "CoastSharpThdQ8": 128, "CoastExitCount": 1,
            "AeScalarMode": "raw_sum", "OnlineCsbcMode": "lifecycle_0a", "CsbcScanLagsPerFrame": 2,
            "SurfaceMode": "manual",
        }, lift_frame=600)
    else:
        print(f"[WARN] Glass dataset not found: {glass_1ips}")

    if os.path.exists(mp_14):
        f_mp = load_roi_frames(mp_14, max_frames=2000)
        # Case 4: 2602 box2_saddle3 (4b>>5) + parabolic_2d_decomp (Leo 64x64->40x40)
        all_ok &= run_case(exe_path, "2602_b2s3_4b5_Decomp_LeoMP14", f_mp, {
            "FpnMode": "none", "FilterType": "box2_saddle3", "FeatureBits": 4, "FeatureShift": 5,
            "SubpixelMode": "parabolic_2d_decomp", "CoastSharpThdQ8": 0, "OnlineCsbcMode": "off",
            "SurfaceMode": "manual",
        })
        # Case 4b: 2602 box2_saddle3 (4b>>5) + CLZ S7 (0-mul S16) & CLZ S8 (S18)
        all_ok &= run_case(exe_path, "2602_b2s3_4b5_CLZ_S7_LeoMP14", f_mp, {
            "FpnMode": "none", "FilterType": "box2_saddle3", "FeatureBits": 4, "FeatureShift": 5,
            "SubpixelMode": "parabolic_2d_clz_s7", "CoastSharpThdQ8": 0, "OnlineCsbcMode": "off",
            "SurfaceMode": "manual",
        })
        all_ok &= run_case(exe_path, "2602_b2s3_4b5_CLZ_S8_LeoMP14", f_mp, {
            "FpnMode": "none", "FilterType": "box2_saddle3", "FeatureBits": 4, "FeatureShift": 5,
            "SubpixelMode": "parabolic_2d_clz_s8", "CoastSharpThdQ8": 0, "OnlineCsbcMode": "off",
            "SurfaceMode": "manual",
        })
        for cname, flt, fsh in [
            ("v3_bp3x7r0_4b8_CLZ_S9_LeoMP14", "bandpass3x7_r0", 8),
            ("v3_box2lap4_4b5_CLZ_S9_LeoMP14", "box2_lap4", 5),
            ("v3_box2lap8_4b6_CLZ_S9_LeoMP14", "box2_lap8", 6),
            ("v3_dog5x5zn_4b6_CLZ_S9_LeoMP14", "dog5x5_zn", 6),
            ("v3_widedog5_4b7_CLZ_S9_LeoMP14", "wide_dog5x5", 7),
        ]:
            all_ok &= run_case(exe_path, cname, f_mp[:1000], {
                "FpnMode": "none", "FilterType": flt, "FeatureBits": 4, "FeatureShift": fsh,
                "SubpixelMode": "parabolic_2d_clz_s9", "CoastSharpThdQ8": 0, "OnlineCsbcMode": "off",
                "SurfaceMode": "manual",
            })
        # Case 5: Stage D Auto Surface Switch (Glass -> MousePad -> Glass synthetic concat on 36x36)
        if os.path.exists(glass_1ips):
            f_mp36 = f_mp[:400, 2:38, 2:38]
            f_concat = np.concatenate([f_glass[:300], f_mp36, f_glass[300:600]], axis=0)
            all_ok &= run_case(exe_path, "StageD_AutoSurface_4b8_Glass_MP_Glass", f_concat, {
                "FpnMode": "csbc", "FilterType": "bandpass3x7", "FeatureBits": 4, "FeatureShift": 8,
                "SubpixelMode": "parabolic_2d_decomp", "CoastSharpThdQ8": 128,
                "AeScalarMode": "raw_sum", "OnlineCsbcMode": "cold", "CsbcScanLagsPerFrame": 2,
                "SurfaceMode": "auto", "InitialSurface": "glass", "SurfaceDebounce": 24,
            })
    else:
        print(f"[WARN] MousePad 14 dataset not found: {mp_14}")

    if os.path.exists(leo_glass):
        f_leo = load_roi_frames(leo_glass, max_frames=2000)
        all_ok &= run_case(exe_path, "ToG_4b8_ColdK2_Leo64x64_4ips", f_leo, {
            "FpnMode": "csbc", "FilterType": "bandpass3x7", "FeatureBits": 4, "FeatureShift": 8,
            "SubpixelMode": "parabolic_2d_decomp", "CoastSharpThdQ8": 128, "CoastExitCount": 1,
            "AeScalarMode": "raw_sum", "OnlineCsbcMode": "cold", "CsbcScanLagsPerFrame": 2,
            "SurfaceMode": "manual",
        })
        all_ok &= run_case(exe_path, "v4_MiniAnchorCold_K2_Leo64x64_4ips", f_leo, {
            "FpnMode": "csbc", "FilterType": "bandpass3x7", "FeatureBits": 4, "FeatureShift": 8,
            "SubpixelMode": "parabolic_2d_clz_s9", "CoastSharpThdQ8": 128, "CoastExitCount": 1,
            "AeScalarMode": "raw_sum", "OnlineCsbcMode": "mini_anchor_cold", "CsbcScanLagsPerFrame": 2,
            "SurfaceMode": "manual",
        })
        all_ok &= run_case(exe_path, "v4_Lifecycle0A_K2_Leo64x64_4ips", f_leo, {
            "FpnMode": "csbc", "FilterType": "bandpass3x7", "FeatureBits": 4, "FeatureShift": 8,
            "SubpixelMode": "parabolic_2d_clz_s9", "CoastSharpThdQ8": 128, "CoastExitCount": 1,
            "AeScalarMode": "raw_sum", "OnlineCsbcMode": "lifecycle_0a", "CsbcScanLagsPerFrame": 2,
            "SurfaceMode": "manual",
        })

    # Case 6: v5 Full-Scene Skating Bit-True Parity (Proj1D, Pyramid, SparseProbe + CSBC Glass loss_reacq)
    rng_v5 = np.random.default_rng(2026)
    tex_big = rng_v5.normal(0.0, 1.0, size=(256, 256))
    fft_t = np.fft.fft2(tex_big)
    ky_t = np.fft.fftfreq(256)[:, None]
    kx_t = np.fft.fftfreq(256)[None, :]
    kr_t = np.hypot(kx_t, ky_t)
    band_t = np.exp(-((kr_t - 0.14) / 0.10) ** 2) + 0.5 * np.exp(-((kr_t - 0.05) / 0.04) ** 2)
    desk_surf = np.clip(512.0 + 140.0 * (lambda z: (z - z.mean()) / (z.std() + 1e-6))(np.real(np.fft.ifft2(fft_t * band_t))), 40, 980)
    f_skate_desk = np.zeros((70, 40, 40), dtype=np.int16)
    px_d, py_d = 20.0, 20.0
    for fi in range(70):
        if 20 <= fi < 50:
            px_d += 8.0
            py_d -= 5.0
        elif fi >= 50:
            px_d -= 7.0
            py_d += 4.0
        else:
            px_d += 1.0
        x0, y0 = int(round(px_d)) % 256, int(round(py_d)) % 256
        xs_d = (np.arange(40) + x0) % 256
        ys_d = (np.arange(40) + y0) % 256
        f_skate_desk[fi] = desk_surf[np.ix_(ys_d, xs_d)].astype(np.int16)

    for lmode in ("proj1d", "pyramid", "sparse_probe"):
        all_ok &= run_case(exe_path, f"v5_Desk_Skating_{lmode}", f_skate_desk, {
            "FpnMode": "none", "FilterType": "box2_saddle3", "FeatureBits": 4, "FeatureShift": 5,
            "SubpixelMode": "parabolic_2d_clz_s9", "CoastSharpThdQ8": 0, "OnlineCsbcMode": "off",
            "SurfaceMode": "manual", "LandingPredMode": lmode, "LandingMaxRange": 16,
            "LandingConfirmFrames": 2, "LandingSimThdQ6": 22, "LandingMaxFrames": 24,
        }, lift_frame=20)

    if os.path.exists(glass_1ips):
        fpn_base = f_glass[0].astype(np.float64)
        f_skate_glass = np.zeros((80, 36, 36), dtype=np.int16)
        yy_g, xx_g = np.mgrid[0:36, 0:36]
        gx_p, gy_p = 18.0, 18.0
        for fi in range(80):
            if 20 <= fi < 50:
                gx_p += 3.0
                gy_p -= 2.0
            elif fi >= 50:
                gx_p -= 3.0
                gy_p += 2.0
            else:
                gx_p += 0.5
            dx_g = ((xx_g - (gx_p % 36) + 18) % 36) - 18
            dy_g = ((yy_g - (gy_p % 36) + 18) % 36) - 18
            dust = 45.0 * np.exp(-(dx_g * dx_g + dy_g * dy_g) / 6.0)
            f_skate_glass[fi] = np.clip(np.round(fpn_base + dust), 0, 1023).astype(np.int16)
        all_ok &= run_case(exe_path, "v5_Glass_CSBC_Skating_pyramid", f_skate_glass, {
            "FpnMode": "csbc", "FilterType": "bandpass3x7", "FeatureBits": 4, "FeatureShift": 8,
            "SubpixelMode": "parabolic_2d_clz_s9", "CoastSharpThdQ8": 128, "CoastExitCount": 1,
            "AeScalarMode": "raw_sum", "OnlineCsbcMode": "off", "CsbcScanLagsPerFrame": 0,
            "SurfaceMode": "manual", "LandingPredMode": "pyramid", "LandingMaxRange": 16,
            "LandingConfirmFrames": 2, "LandingSimThdQ6": 22, "LandingMaxFrames": 24,
        }, use_offline_csbc=True, lift_frame=20)

    print("\nOVERALL RESULT:", "ALL PASS (0 BIT MISMATCH, OVERFLOW=0)" if all_ok else "FAILED")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
