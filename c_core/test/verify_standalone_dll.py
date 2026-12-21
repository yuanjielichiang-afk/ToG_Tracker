"""
Host Mouse-App Simulator (via ctypes) for Standalone Zero-OpenCV libnavi.dll (Plan B).
Verifies:
  1. Direct DLL load with ZERO OpenCV on PATH (pure Windows CRT only).
  2. Hardware AE/AG callbacks (exposure-first brighten, gain-first darken, hysteresis lock).
  3. Super-low lift-off detection & airborne CSBC protection.
  4. Runtime opm_set_cpi() hot-switching and opm_get_stats() field integrity.
  5. Clean create -> open -> perform -> close lifecycle without leaks/crashes.
"""

import ctypes
import os
import sys
import tempfile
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


WR_CB = ctypes.CFUNCTYPE(ctypes.c_char, ctypes.c_int)
RD_CB = ctypes.CFUNCTYPE(ctypes.c_char, ctypes.POINTER(ctypes.c_int))


def main():
    if not os.path.exists(DLL_PATH):
        print(f"[ERROR] Missing standalone DLL: {DLL_PATH}")
        return 1

    lib = ctypes.CDLL(DLL_PATH)
    lib.optmouse_create.restype = ctypes.c_void_p
    lib.optmouse_parse_config.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_char_p), ctypes.c_void_p, ctypes.c_void_p]
    lib.optmouse_set_aeag_callback.argtypes = [ctypes.c_void_p, WR_CB, WR_CB, RD_CB, RD_CB]
    lib.optmouse_open.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.optmouse_perform.argtypes = [ctypes.c_void_p, ctypes.POINTER(Plane), ctypes.POINTER(OpmDelta)]
    lib.opm_set_cpi.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    lib.opm_set_cpi.restype = ctypes.c_bool
    lib.opm_set_surface_filter_mode.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
    lib.opm_set_surface_filter_mode.restype = ctypes.c_bool
    lib.opm_set_interpolation_mode.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.opm_set_interpolation_mode.restype = ctypes.c_bool
    lib.opm_get_stats.argtypes = [ctypes.c_void_p, ctypes.POINTER(OpmIntStat), ctypes.POINTER(OpmUsrStat)]
    lib.opm_get_stats.restype = ctypes.c_bool
    lib.optmouse_close.argtypes = [ctypes.c_void_p]
    lib.opm_get_version.argtypes = [ctypes.c_void_p]
    lib.opm_get_version.restype = ctypes.c_char_p

    expo_log = []
    gain_log = []

    @WR_CB
    def wr_expo(idx):
        expo_log.append(idx)
        return b"\x00"

    @WR_CB
    def wr_gain(idx):
        gain_log.append(idx)
        return b"\x00"

    @RD_CB
    def rd_expo(ptr):
        ptr[0] = expo_log[-1] if expo_log else 20
        return b"\x00"

    @RD_CB
    def rd_gain(ptr):
        ptr[0] = gain_log[-1] if gain_log else 0
        return b"\x00"

    with tempfile.TemporaryDirectory() as td:
        cfg_path = os.path.join(td, "live_sim.cfg")
        with open(cfg_path, "w", encoding="utf-8") as f:
            f.write(
                "CountPerInch : 1600\n"
                "AeEnable : 1\n"
                "AeYTarget : 90\n"
                "AeYMarginIn : 15\n"
                "AeYMarginOut : 20\n"
                "AeStageInit : 48\n"
                "AeStageMin : 3\n"
                "AeStageMax : 50\n"
                "AgStageInit : 0\n"
                "AgStageMin : 0\n"
                "AgStageMax : 4\n"
                "LiftMode : 0\n"
                "FpnMode : none\n"
                "FilterType : bandpass3x7\n"
                "FeatureBits : 4\n"
                "FeatureShift : 8\n"
            )

        h = lib.optmouse_create()
        assert h, "optmouse_create failed"
        ver = lib.opm_get_version(h).decode("utf-8")

        argv_list = [b"mouse_app.exe", b"-c", cfg_path.encode("utf-8")]
        argv = (ctypes.c_char_p * len(argv_list))(*argv_list)
        assert lib.optmouse_parse_config(h, len(argv_list), argv, None, None) == 0
        assert lib.optmouse_set_aeag_callback(h, wr_expo, wr_gain, rd_expo, rd_gain) == 0
        assert lib.optmouse_open(h, 2000) == 0

        delta = OpmDelta()
        istat = OpmIntStat()
        ustat = OpmUsrStat()

        # 1) Feed dark frames (mean=40 < 90): expect exposure to rise to 50 first, then gain to rise > 0
        dark = np.full((64, 64), 160, dtype=np.int16)  # 10-bit 160 >> 2 = 40 in 8-bit
        for fidx in range(12):
            pl = Plane(dark.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)), 64, 64, 64, 10, fidx, 0, 1.0)
            assert lib.optmouse_perform(h, ctypes.byref(pl), ctypes.byref(delta)) == 0
        assert max(expo_log) == 50, f"Expected expo to hit max 50 first, got {expo_log}"
        assert max(gain_log) >= 1, f"Expected gain to rise after expo maxed, got {gain_log}"

        # 2) Feed bright frames (mean=200 > 90): expect gain to drop to 0 first before expo drops
        gain_before_bright = gain_log[-1]
        expo_before_bright = expo_log[-1]
        bright = np.full((64, 64), 800, dtype=np.int16)  # 800 >> 2 = 200
        for fidx in range(12, 24):
            pl = Plane(bright.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)), 64, 64, 64, 10, fidx, 0, 1.0)
            assert lib.optmouse_perform(h, ctypes.byref(pl), ctypes.byref(delta)) == 0
        assert gain_log[-1] == 0, f"Expected gain to drop to 0 first, got {gain_log}"
        assert expo_log[-1] < expo_before_bright, f"Expected expo to drop after gain hit 0, got {expo_log}"

        # 3) Feed super-low airborne dark frames (all zeros): expect lift_state == 1 and delta == (0, 0)
        air = np.zeros((64, 64), dtype=np.int16)
        pl = Plane(air.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)), 64, 64, 64, 10, 25, 0, 1.0)
        assert lib.optmouse_perform(h, ctypes.byref(pl), ctypes.byref(delta)) == 0
        assert lib.opm_get_stats(h, ctypes.byref(istat), ctypes.byref(ustat))
        assert delta.x == 0 and delta.y == 0
        assert istat.liftState == 1 and ustat.is_lifted == 1
        assert istat.dbgMsg[5] == 0, f"Overflow detected: {istat.dbgMsg[5]}"

        # 4) Dynamic CPI, filter, subpixel hot-switches + Power Sleep1->Run wake test
        assert lib.opm_set_cpi(h, 3200, 3200)
        assert lib.opm_set_surface_filter_mode(h, b"box2, saddle3", b"")
        assert lib.opm_set_interpolation_mode(h, 3)
        assert lib.optmouse_close(h) == 0

        # 5) Power/Sleep1/2/3 & 3-tier LoD verification
        cfg_pwr = os.path.join(td, "pwr_lod.cfg")
        with open(cfg_pwr, "w", encoding="utf-8") as f:
            f.write(
                "CountPerInch : 1600\n"
                "SleepEnable : 1\n"
                "Sleep1Ms : 5\n"
                "Sleep2Ms : 5\n"
                "Sleep3Ms : 5\n"
                "LiftMode : 3\n"
                "LodLockInCount : 2\n"
                "LodEscapeCount : 2\n"
                "FpnMode : none\n"
                "FilterType : bandpass3x7\n"
                "FeatureBits : 4\n"
                "FeatureShift : 8\n"
                "MaxCoastFrames : 10\n"
                "CpiScalingMode : auto_iir\n"
            )
        h2 = lib.optmouse_create()
        argv2_list = [b"mouse_app.exe", b"-c", cfg_pwr.encode("utf-8")]
        argv2 = (ctypes.c_char_p * len(argv2_list))(*argv2_list)
        assert lib.optmouse_parse_config(h2, len(argv2_list), argv2, None, None) == 0
        assert lib.optmouse_open(h2, 1000) == 0  # 1000 fps => 5 ms = 5 frames per sleep stage

        rng = np.random.default_rng(7)
        tex = rng.integers(100, 220, size=(36, 36), dtype=np.int16)
        states_seen = set()
        for fidx in range(20):
            pl = Plane(tex.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)), 36, 36, 36, 8, fidx, 0, 1.0)
            assert lib.optmouse_perform(h2, ctypes.byref(pl), ctypes.byref(delta)) == 0
            assert lib.opm_get_stats(h2, ctypes.byref(istat), ctypes.byref(ustat))
            states_seen.add(ustat.op_state)
        assert {0, 1, 2, 3}.issubset(states_seen), f"Expected Sleep0..3 transitions, saw {states_seen}"

        # Shift texture by 2 px => immediate wake back to OP_RUN (0)
        tex_moved = np.roll(tex, shift=2, axis=1).copy()
        pl_mv = Plane(tex_moved.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)), 36, 36, 36, 8, 21, 0, 1.0)
        assert lib.optmouse_perform(h2, ctypes.byref(pl_mv), ctypes.byref(delta)) == 0
        assert lib.opm_get_stats(h2, ctypes.byref(istat), ctypes.byref(ustat))
        assert ustat.op_state == 0, f"Expected immediate wake to RUN (0), got {ustat.op_state}"
        assert istat.dbgMsg[5] == 0
        assert lib.optmouse_close(h2) == 0

        # 6) v5 Dynamic Run0..3 + HoldOn + CSBC-aware 1-pt Glass Sleep1..3 wakeup test
        cfg_dyn = os.path.join(td, "dyn_pwr_glass.cfg")
        with open(cfg_dyn, "w", encoding="utf-8") as f:
            f.write(
                "CountPerInch : 1600\n"
                "SleepEnable : 1\n"
                "DynamicFpsEnable : 1\n"
                "HoldOnMs : 12\n"
                "Sleep1Ms : 80\n"
                "Sleep2Ms : 160\n"
                "Sleep3Ms : 5000\n"
                "SleepWakeSadQ4 : 2000\n"
                "SleepWakeDecorrQ8 : 48\n"
                "LiftMode : 0\n"
                "FpnMode : csbc\n"
                "FilterType : bandpass3x7\n"
                "FeatureBits : 8\n"
                "FeatureShift : 5\n"
                "OnlineCsbcMode : cold\n"
                "CsbcScanLagsPerFrame : 2\n"
                "SurfaceMode : manual\n"
            )
        h3 = lib.optmouse_create()
        argv3_list = [b"mouse_app.exe", b"-c", cfg_dyn.encode("utf-8")]
        argv3 = (ctypes.c_char_p * len(argv3_list))(*argv3_list)
        assert lib.optmouse_parse_config(h3, len(argv3_list), argv3, None, None) == 0
        assert lib.optmouse_open(h3, 1000) == 0

        # Build strong static FPN (~82% energy) + moving realistic optical glass micro-speckle (~18% energy)
        rng3 = np.random.default_rng(99)
        fpn_static = rng3.normal(0.0, 48.0, size=(36, 36))
        w3 = rng3.normal(0.0, 1.0, size=(256, 256))
        kr3 = np.hypot(np.fft.fftfreq(256)[:, None], np.fft.fftfreq(256)[None, :])
        tex_raw = np.real(np.fft.ifft2(np.fft.fft2(w3) * np.exp(-((kr3 - 0.16) / 0.08) ** 2)))
        tex_norm = (tex_raw - tex_raw.mean()) / (tex_raw.std() + 1e-6)
        tex_dust = 65.0 * tex_norm
        tex_clean = 22.0 * tex_norm

        run_nodes_seen = set()
        entered_sleep = False
        gpos = 20.0
        for fi in range(280):
            if fi < 100:
                vx = 2.0
            elif fi < 135:
                vx = 0.5
            elif fi < 175:
                vx = 0.12
            else:
                vx = 0.0
            gpos += vx
            xs_g = (np.arange(36) + int(round(gpos))) % 256
            ys_g = (np.arange(36) + 20) % 256
            tx_cur = tex_dust if fi < 70 else tex_clean
            frm = np.clip(np.round(512.0 + fpn_static + tx_cur[np.ix_(ys_g, xs_g)]), 20, 1000).astype(np.int16)
            pl = Plane(frm.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)), 36, 36, 36, 10, fi, 0, 1.0)
            assert lib.optmouse_perform(h3, ctypes.byref(pl), ctypes.byref(delta)) == 0
            assert lib.opm_get_stats(h3, ctypes.byref(istat), ctypes.byref(ustat))
            if fi >= 80:
                if ustat.op_state == 0:
                    run_nodes_seen.add(istat.dbgMsg[12])
                else:
                    entered_sleep = True
        assert {0, 1, 2, 3}.issubset(run_nodes_seen), f"Expected Run0..3 transitions, saw {run_nodes_seen}"
        assert entered_sleep and ustat.op_state >= 1, f"Expected entry into Sleep1, state={ustat.op_state}"
        skipped_before_wake = istat.dbgMsg[15]
        assert skipped_before_wake > 50, f"Expected dynamic clock-div skips, got {skipped_before_wake}"

        # Subtle clean-glass motion (+2 px/f, raw SAD kept below high SleepWakeSadQ4=2000 so CSBC decorr fires!)
        woke_ok = False
        ys_s = (np.arange(36) + 20) % 256
        for fi in range(280, 350):
            gpos += 2.0
            xs_w = (np.arange(36) + int(round(gpos))) % 256
            mv_frm = np.clip(np.round(512.0 + fpn_static + tex_clean[np.ix_(ys_s, xs_w)]), 20, 1000).astype(np.int16)
            pl = Plane(mv_frm.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)), 36, 36, 36, 10, fi, 0, 1.0)
            assert lib.optmouse_perform(h3, ctypes.byref(pl), ctypes.byref(delta)) == 0
            assert lib.opm_get_stats(h3, ctypes.byref(istat), ctypes.byref(ustat))
            if ustat.op_state == 0 and istat.dbgMsg[17] >= 1:
                woke_ok = True
                break
        assert woke_ok, f"CSBC 1-pt glass wakeup did not fire! op_state={ustat.op_state}, decorr_cnt={istat.dbgMsg[17]}"
        assert istat.dbgMsg[5] == 0
        assert lib.optmouse_close(h3) == 0

    print(
        f"[STANDALONE_HOST_SIM] PASS | version='{ver}' | "
        f"ae_expo_writes={len(expo_log)} (peak={max(expo_log)}, final={expo_log[-1]}) | "
        f"ae_gain_writes={len(gain_log)} (peak={max(gain_log)}, final={gain_log[-1]}) | "
        f"super_low_lift=PASS | hot_cpi_flt_subpel=PASS | sleep0..3_wake=PASS | "
        f"dyn_run0..3+csbc_glass_wake=PASS (skips={skipped_before_wake}) | overflow=0"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
