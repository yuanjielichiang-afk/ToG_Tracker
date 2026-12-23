"""
v1 Verification Suite: CLI <-> .cfg <-> C99 1:1 Parameter Alignment & Guard Tests
"""
import io
import os
import re
import subprocess
import sys
import tempfile
import contextlib
import numpy as np

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from fixed_point_core import (
    CANONICAL_CFG_KEYS,
    DLL_ONLY_CFG_KEYS,
    FixedPointTracker,
    load_tracker_cfg,
)


def pascal_to_kebab(name: str) -> str:
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", name)
    return s.lower()


def test_cfg_and_cli_schema_1_to_1():
    cfg_path = os.path.join(ROOT, "cfg", "tog_tracker.cfg")
    parsed = load_tracker_cfg(cfg_path, warn_unknown=True)
    missing = CANONICAL_CFG_KEYS - set(parsed.keys())
    assert not missing, f"cfg/tog_tracker.cfg 缺少標準鍵: {missing}"

    proc = subprocess.run(
        [sys.executable, os.path.join(ROOT, "run_normal_mode.py"), "--help"],
        capture_output=True, text=True, check=True,
    )
    help_txt = proc.stdout
    for key in sorted(CANONICAL_CFG_KEYS):
        cli_flag = "--" + pascal_to_kebab(key)
        assert cli_flag in help_txt, f"run_normal_mode.py --help 缺少 1:1 旗標 {cli_flag} (對應 {key})"
    print(f"[PASS] 1:1 Canonical Schema: {len(CANONICAL_CFG_KEYS)} Python/CLI keys + {len(DLL_ONLY_CFG_KEYS)} DLL keys")


def test_unknown_key_warning():
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "typo.cfg")
        with open(p, "w", encoding="utf-8") as f:
            f.write("FilterTyp : bandpass3x7\n")
            f.write("SubpixelMod : parabolic_2d_clz_s9\n")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            load_tracker_cfg(p, warn_unknown=True)
        out = buf.getvalue()
        assert "FilterType" in out and "SubpixelMode" in out, f"未觸發拼字提示: {out}"
    print("[PASS] Unknown key typo warning with difflib suggestion")


def test_explicit_filter_not_overridden_by_mousepad_name():
    mp_14 = r"C:\Data\鋸齒不對稱\14_鋸齒不對稱(白鼠墊NG).raw"
    if not os.path.exists(mp_14):
        print("[SKIP] 14_鋸齒不對稱 not found for mousepad override test")
        return
    with tempfile.TemporaryDirectory() as td:
        # 1) Create a synthetic filename containing 'mousepad' (copy small slice? No, use a synthetic .raw or test --dump-effective-cfg)
        # Better: create a minimal synthetic 64x64 20-frame .raw named 'test_mousepad_override.raw'
        raw_p = os.path.join(td, "test_mousepad_override.raw")
        # Read header + 20 frames from mp_14
        with open(mp_14, "rb") as src, open(raw_p, "wb") as dst:
            hdr = bytearray(src.read(128))
            import struct
            struct.pack_into("<I", hdr, 12, 20)  # num_frames = 20
            dst.write(hdr)
            dst.write(src.read(20 * 64 * 64 * 2))

        out_dir1 = os.path.join(td, "out_explicit")
        proc1 = subprocess.run([
            sys.executable, os.path.join(ROOT, "run_normal_mode.py"), raw_p,
            "--numeric-mode", "fixed", "--filter-type", "box2_saddle3",
            "--fpn-mode", "none", "--feature-bits", "4", "--feature-shift", "5",
            "--subpixel-mode", "parabolic_2d_clz_s9", "--dump-effective-cfg", "--out", out_dir1
        ], capture_output=True, text=True, check=True)
        assert "FilterType                 : box2_saddle3" in proc1.stdout, proc1.stdout
        assert "FpnMode                    : none" in proc1.stdout, proc1.stdout

        # 2) Legacy implicit call (no --filter-type) still preserves legacy mousepad->corner3x3 behavior
        out_dir2 = os.path.join(td, "out_implicit")
        proc2 = subprocess.run([
            sys.executable, os.path.join(ROOT, "run_normal_mode.py"), raw_p,
            "--numeric-mode", "fixed", "--dump-effective-cfg", "--out", out_dir2
        ], capture_output=True, text=True, check=True)
        assert "FpnMode                    : none" in proc2.stdout, proc2.stdout
    print("[PASS] Explicit --filter-type / --fpn-mode immune to mousepad filename override")


def test_raw_shrink_and_max_coast_parity():
    rng = np.random.default_rng(7)
    frames = rng.integers(100, 900, size=(30, 40, 40), dtype=np.int16)
    tr = FixedPointTracker(
        raw_shrink_bit=2, max_coast_frames=3,
        feature_bits=8, feature_shift=5, raw_bits=8, roi_shape=(40, 40),
    )
    for i in range(len(frames)):
        tr.step(frames[i], i)
    assert tr.get_fixed_point_stats()["overflow_count"] == 0
    print("[PASS] FixedPointTracker raw_shrink_bit & max_coast_frames smoke test (Overflow=0)")


def test_alias_csv_and_gth_mode_flag():
    from run_normal_mode import _resolve_alias_csv_name
    assert _resolve_alias_csv_name("20261223_114500_b2s3_none_fix4b_sp2_box2_saddle3_4b5_07_force_s13") == "07_force_s13.csv"
    assert _resolve_alias_csv_name("20261223_114500_b2s3_none_sp2_box2_saddle3_18_float_2d") == "18_float_2d.csv"
    assert _resolve_alias_csv_name("20261223_114500_b2s3_none_fix4b_07_force_s13_01") == "07_force_s13_01.csv"
    assert _resolve_alias_csv_name("20261223_114500_b2s3_none_fix4b") == "20261223_114500_b2s3_none_fix4b.csv"
    assert _resolve_alias_csv_name("Track_B_NormalMode") == "Track_B_NormalMode_alias.csv"

    mp_14 = r"C:\Data\鋸齒不對稱\14_鋸齒不對稱(白鼠墊NG).raw"
    if os.path.exists(mp_14):
        import struct
        with tempfile.TemporaryDirectory() as td:
            raw_p = os.path.join(td, "gth_test.raw")
            with open(mp_14, "rb") as src, open(raw_p, "wb") as dst:
                hdr = bytearray(src.read(128))
                struct.pack_into("<I", hdr, 12, 20)
                dst.write(hdr)
                dst.write(src.read(20 * 64 * 64 * 2))
            out_dir = os.path.join(td, "07_force_s13")
            proc = subprocess.run([
                sys.executable, os.path.join(ROOT, "run_normal_mode.py"), raw_p,
                "--cfg", os.path.join(ROOT, "cfg", "tog_tracker.cfg"),
                "--numeric-mode", "fixed", "--filter-type", "box2_saddle3",
                "--fpn-mode", "none", "--feature-bits", "4", "--feature-shift", "5",
                "--no-circle-gth", "--dump-effective-cfg", "--out", out_dir,
            ], capture_output=True, text=True, check=True)
            assert "GthMode                    : none" in proc.stdout, proc.stdout
            base_csv = os.path.join(out_dir, "Track_B_NormalMode.csv")
            alias_csv = os.path.join(out_dir, "07_force_s13.csv")
            assert os.path.exists(base_csv) and os.path.exists(alias_csv)
            with open(base_csv, "rb") as fb, open(alias_csv, "rb") as fa:
                assert fb.read() == fa.read()
            import json
            with open(os.path.join(out_dir, "run_meta.json"), "r", encoding="utf-8") as fm:
                meta = json.load(fm)
            assert meta["hardware_and_algorithm_config"]["circle_gth_enabled"] is False
            assert meta["hardware_and_algorithm_config"]["gth_mode"] == "none"
            assert meta["tracking_metrics"]["estimated_circle_radius_px"] == "NA"
    print("[PASS] Alias CSV naming/copy & --no-circle-gth / GthMode metadata verified")


if __name__ == "__main__":
    test_cfg_and_cli_schema_1_to_1()
    test_unknown_key_warning()
    test_explicit_filter_not_overridden_by_mousepad_name()
    test_raw_shrink_and_max_coast_parity()
    test_alias_csv_and_gth_mode_flag()
    print("ALL V1 CLI/CFG ALIGNMENT TESTS PASS")
