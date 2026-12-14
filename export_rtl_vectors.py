"""
========================================================================================
ToG / 2602 Full-Pipeline RTL Verification Vector Exporter (Bit-True Golden Reference)
========================================================================================
Exports bit-exact per-frame pipeline intermediates, HEX memory images (row-major:
top-to-bottom row, left-to-right column), lookup tables, and bit-width report for
Verilog / SystemVerilog testbench verification.

Usage examples:
  py export_rtl_vectors.py "C:\\Data\\鋸齒不對稱\\14_鋸齒不對稱(白鼠墊NG).raw" --profile 2602 --start-frame 24300 --num-frames 100
  py export_rtl_vectors.py "C:\\Data\\testPattern玻璃\\20260529\\Circle\\Clean Glass\\Radius 0.5 inch\\P3950_Circle_0.5inch_1rev_1ips\\Image\\P3950_Circle_0.5inch_1rev_1ips-1.raw" --profile tog --start-frame 400 --num-frames 100
========================================================================================
"""

import argparse
import csv
import json
import os
import sys
import numpy as np

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from step1_anchor_and_textureless_analyzer import OpniRawIO
from run_normal_mode import crop_roi
from fixed_point_core import (
    FixedPointTracker,
    INV_Q16,
    build_sym_lag_pairs,
    load_tracker_cfg,
    sym_round_rshift,
    _extract_parabolic_linear_sys,
)


def int_to_twos_hex(val, bits):
    """Format signed/unsigned integer as fixed-width two's complement uppercase HEX."""
    mask = (1 << bits) - 1
    hex_chars = (bits + 3) // 4
    return f"{int(val) & mask:0{hex_chars}X}"


def write_frames_hex(path, frames_list, bits):
    """Write list of 2D arrays in row-major order (row 0..H-1, column 0..W-1), one pixel per entry."""
    mask = (1 << bits) - 1
    hex_chars = (bits + 3) // 4
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for fi, arr in frames_list:
            h, w = arr.shape
            f.write(f"// frame_idx={fi} height(rows)={h} width(columns)={w} bits={bits}\n")
            for r in range(h):
                row_tokens = [f"{int(arr[r, c]) & mask:0{hex_chars}X}" for c in range(w)]
                f.write(" ".join(row_tokens) + "\n")


class TracingFixedPointTracker(FixedPointTracker):
    """
    Lightweight instrumentation wrapper around FixedPointTracker.
    Does NOT modify any arithmetic, control flow, or state transitions.
    Captures intermediate signals for RTL testbench vector export.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._last_feat = None
        self._last_patch = None
        self._last_subpel_out = (0, 0)
        self._subpel_called = False

    def preprocess_frame_int(self, raw_frame):
        feat = super().preprocess_frame_int(raw_frame)
        self._last_feat = feat
        return feat

    def _compute_subpixel(self, patch_int):
        self._last_patch = np.array(patch_int, dtype=np.int64, copy=True)
        self._subpel_called = True
        sx, sy = super()._compute_subpixel(patch_int)
        self._last_subpel_out = (int(sx), int(sy))
        return sx, sy

    def step_traced(self, raw_frame, frame_idx):
        self._last_patch = None
        self._last_subpel_out = (0, 0)
        self._subpel_called = False

        # Snapshot pre-step state needed to reconstruct exact px, py, u_idx, v_idx, recenter
        had_ref = self.ref_frame is not None
        prev_last_dx = self.last_dx_q8
        prev_last_dy = self.last_dy_q8
        prev_vx = self.vx_q8
        prev_vy = self.vy_q8
        prev_global_x = self.global_x_q8
        prev_global_y = self.global_y_q8
        prev_out_gx = self.out_global_x_q8
        prev_out_gy = self.out_global_y_q8
        prev_recenter = self.stats['recenter_frames']
        prev_coast = self.stats['coast_frames']

        ae_sum = int(np.sum(raw_frame, dtype=np.int32))
        bg_sum_shr4 = max(1, ae_sum >> 4)

        res = self.step(raw_frame, frame_idx)

        px = sym_round_rshift(prev_last_dx + prev_vx, 8) if had_ref else 0
        py = sym_round_rshift(prev_last_dy + prev_vy, 8) if had_ref else 0
        is_coasting = 1 if (self.stats['coast_frames'] > prev_coast) else 0
        recenter = 1 if (self.stats['recenter_frames'] > prev_recenter) else 0

        if res['int_peak'] is not None:
            dx_int, dy_int = res['int_peak']
            u_idx = int(dx_int - px + self.r)
            v_idx = int(dy_int - py + self.r)
        else:
            u_idx, v_idx = -1, -1

        if self._subpel_called and self._last_patch is not None:
            patch = self._last_patch
            a1, a2, d_x, d_y, a5 = _extract_parabolic_linear_sys(patch)
            sx_q5, sy_q5 = self._last_subpel_out
        else:
            patch = np.zeros((3, 3), dtype=np.int64)
            a1 = a2 = d_x = d_y = a5 = 0
            sx_q5 = sy_q5 = 0

        fdx_q8 = self.global_x_q8 - prev_global_x
        fdy_q8 = self.global_y_q8 - prev_global_y
        out_dx_q8 = self.out_global_x_q8 - prev_out_gx
        out_dy_q8 = self.out_global_y_q8 - prev_out_gy
        dx_q8 = prev_last_dx + fdx_q8 if had_ref else 0
        dy_q8 = prev_last_dy + fdy_q8 if had_ref else 0

        trace = {
            'frame_idx': int(frame_idx),
            'ae_sum': ae_sum,
            'bg_sum_shr4': bg_sum_shr4,
            'ae_scale_q8': int(self._frame_ae_scale_q8),
            'px': int(px),
            'py': int(py),
            'best_score': int(res['score']),
            'u_idx': int(u_idx),
            'v_idx': int(v_idx),
            'recenter': int(recenter),
            'patch_r0c0': int(patch[0, 0]), 'patch_r0c1': int(patch[0, 1]), 'patch_r0c2': int(patch[0, 2]),
            'patch_r1c0': int(patch[1, 0]), 'patch_r1c1': int(patch[1, 1]), 'patch_r1c2': int(patch[1, 2]),
            'patch_r2c0': int(patch[2, 0]), 'patch_r2c1': int(patch[2, 1]), 'patch_r2c2': int(patch[2, 2]),
            'a1': int(a1), 'a2': int(a2), 'd_x': int(d_x), 'd_y': int(d_y), 'a5': int(a5),
            'sx_q5': int(sx_q5), 'sy_q5': int(sy_q5),
            'dx_q8': int(dx_q8), 'dy_q8': int(dy_q8),
            'fdx_q8': int(fdx_q8), 'fdy_q8': int(fdy_q8),
            'vx_q8': int(self.vx_q8), 'vy_q8': int(self.vy_q8),
            'is_coasting': int(is_coasting),
            'kf_updated': int(bool(res['kf_updated'])),
            'out_dx_q8': int(out_dx_q8), 'out_dy_q8': int(out_dy_q8),
        }
        return res, trace, self._last_feat.copy()


def build_profile_config(args):
    if args.profile == '2602':
        cfg = {
            'filter_type': 'box2_saddle3',
            'feature_bits': 4,
            'feature_shift': 5,
            'fpn_mode': 'none',
            'ae_scalar': 'none',
            'subpixel_mode': 'parabolic_2d_decomp',
            'coast_sharp_thd': 0,
            'coast_exit_cnt': 1,
            'keyframe_dist': 2.5,
            'search_radius': 1,
        }
    else:
        cfg = {
            'filter_type': 'bandpass3x7',
            'feature_bits': 8,
            'feature_shift': 5,
            'fpn_mode': 'csbc',
            'ae_scalar': 'raw_sum',
            'subpixel_mode': 'parabolic_2d_decomp',
            'coast_sharp_thd': 128,
            'coast_exit_cnt': 1,
            'keyframe_dist': 2.5,
            'search_radius': 1,
        }

    if args.cfg:
        d = load_tracker_cfg(args.cfg)
        if 'FilterType' in d:
            cfg['filter_type'] = d['FilterType']
        if 'FeatureBits' in d:
            cfg['feature_bits'] = int(d['FeatureBits'])
        if 'FeatureShift' in d:
            cfg['feature_shift'] = int(d['FeatureShift'])
        if 'FpnMode' in d:
            cfg['fpn_mode'] = d['FpnMode']
        if 'AeScalarMode' in d:
            cfg['ae_scalar'] = d['AeScalarMode']
        if 'SubpixelMode' in d:
            cfg['subpixel_mode'] = d['SubpixelMode']
        if 'CoastSharpThdQ8' in d:
            cfg['coast_sharp_thd'] = int(d['CoastSharpThdQ8'])
        if 'CoastExitCount' in d:
            cfg['coast_exit_cnt'] = int(d['CoastExitCount'])
        if 'KeyframeDist' in d:
            cfg['keyframe_dist'] = float(d['KeyframeDist'])
        if 'SearchRadius' in d:
            cfg['search_radius'] = int(d['SearchRadius'])

    if args.feature_bits is not None:
        cfg['feature_bits'] = int(args.feature_bits)
    if args.feature_shift is not None:
        cfg['feature_shift'] = int(args.feature_shift)
    if args.subpixel_mode is not None:
        cfg['subpixel_mode'] = args.subpixel_mode
    return cfg


def write_readme(out_dir, cfg, hdr, roi_shape, feat_shape, start_frame, num_frames, self_check_ok):
    raw_bits = int(hdr['bit_depth'])
    feat_bits = int(cfg['feature_bits'])
    raw_hex_w = (raw_bits + 3) // 4
    feat_hex_w = (feat_bits + 3) // 4
    roi_h, roi_w = roi_shape
    feat_h, feat_w = feat_shape
    readme_path = os.path.join(out_dir, "README_VECTOR_FORMAT.md")
    content = f"""# RTL Verification Vector Format ({cfg['profile'].upper()} Profile)

All spatial indexing in this package strictly uses **row-major** order:
- Outer loop: `row` from `0` (top) to `height - 1` (bottom)
- Inner loop: `column` from `0` (left) to `width - 1` (right)

## 1. Export Summary
- **Profile**: `{cfg['profile']}` (`filter={cfg['filter_type']}`, `S{feat_bits} >> {cfg['feature_shift']}`, `fpn={cfg['fpn_mode']}`, `ae_scalar={cfg['ae_scalar']}`, `subpixel={cfg['subpixel_mode']}`)
- **Frame Range**: `[{start_frame} .. {start_frame + num_frames - 1}]` (`{num_frames}` frames; tracker warmed up from frame `0` to `{max(0, start_frame - 1)}`)
- **Self-Check vs Vanilla `FixedPointTracker.step()`**: `{'100% BIT-EXACT PASS (0 mismatches, Overflow=0)' if self_check_ok else 'FAIL'}`

## 2. File Inventory
1. `config_and_tables.json`: Complete configuration, `INV_Q16` reciprocal LUT, `static_bias_table_q8` (41-entry center-symmetric folded array + full `(2L+1)x(2L+1)` grid), `bg_cal_level`, initial state snapshot at `start_frame`, and `bitwidth_report`.
2. `frame_summary.csv`: Per-frame golden outputs & intermediate signals (36 columns):
   - Stage 0: `ae_sum`, `bg_sum_shr4`, `ae_scale_q8`
   - Stage 2: `px`, `py`, `best_score`, `u_idx`, `v_idx`, `recenter`, `patch_r0c0..patch_r2c2` (3x3 patch in `row`, `column` order)
   - Stage 4: `a1`, `a2`, `d_x`, `d_y`, `a5`, `sx_q5`, `sy_q5`
   - Stage 5/6: `dx_q8`, `dy_q8`, `fdx_q8`, `fdy_q8`, `vx_q8`, `vy_q8`, `is_coasting`, `kf_updated`, `out_dx_q8`, `out_dy_q8`
3. `raw_frames.hex`: Unsigned `{raw_bits}`-bit RAW ROI pixels (`{roi_h}` rows x `{roi_w}` columns = `{roi_h * roi_w}` pixels/frame), `{raw_hex_w}`-digit uppercase HEX per pixel.
4. `feat_frames.hex`: Signed `{feat_bits}`-bit two's-complement feature map pixels (`{feat_h}` rows x `{feat_w}` columns = `{feat_h * feat_w}` pixels/frame), `{feat_hex_w}`-digit uppercase HEX per pixel.
5. `init_ref_frame.hex` *(present when `start_frame > 0`)*: Signed `{feat_bits}`-bit two's-complement `ref_frame` SRAM snapshot immediately before `start_frame`.

## 3. Verilog `$readmemh` Example
```systemverilog
localparam int RAW_W  = {roi_w}, RAW_H  = {roi_h}, RAW_PIX  = RAW_W * RAW_H;
localparam int FEAT_W = {feat_w}, FEAT_H = {feat_h}, FEAT_PIX = FEAT_W * FEAT_H;
localparam int N_FRM  = {num_frames};

reg [{raw_bits - 1}:0]         raw_mem  [0 : N_FRM * RAW_PIX  - 1]; // U{raw_bits} ({raw_hex_w} hex chars)
reg signed [{feat_bits - 1}:0] feat_mem [0 : N_FRM * FEAT_PIX - 1]; // S{feat_bits} two's complement ({feat_hex_w} hex chars)

initial begin
    $readmemh("raw_frames.hex",  raw_mem);
    $readmemh("feat_frames.hex", feat_mem);
    // Access frame f, row r, column c:
    //   raw_pix  = raw_mem [f * RAW_PIX  + r * RAW_W  + c];
    //   feat_pix = feat_mem[f * FEAT_PIX + r * FEAT_W + c];
end
```
"""
    with open(readme_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)


def main():
    parser = argparse.ArgumentParser(description="Export bit-exact RTL verification vectors for ToG / 2602")
    parser.add_argument("raw_path", help="Path to input .raw file")
    parser.add_argument("--profile", default="2602", choices=["2602", "tog"], help="Preset hardware profile")
    parser.add_argument("--cfg", default=None, help="Optional .cfg file to override profile parameters")
    parser.add_argument("--feature-bits", type=int, default=None, help="Override FeatureBits (N)")
    parser.add_argument("--feature-shift", type=int, default=None, help="Override FeatureShift")
    parser.add_argument("--subpixel-mode", default=None, help="Override SubpixelMode")
    parser.add_argument("--start-frame", type=int, default=0, help="Start frame index (default: 0)")
    parser.add_argument("--num-frames", type=int, default=100, help="Number of frames to export (default: 100)")
    parser.add_argument("--out-dir", default=None, help="Output directory (default: rtl_vectors/<profile>)")
    args = parser.parse_args()

    cfg = build_profile_config(args)
    cfg['profile'] = args.profile
    out_dir = args.out_dir or os.path.join("rtl_vectors", args.profile)
    os.makedirs(out_dir, exist_ok=True)

    hdr = OpniRawIO.read_header(args.raw_path)
    w, h = hdr['width'], hdr['height']
    roi = (12, 12, 40, 40) if (w == 64 and h == 64) else None
    total_frames = hdr['num_frames']
    start_f = max(0, min(args.start_frame, total_frames - 1))
    end_f = min(total_frames, start_f + args.num_frames)
    n_export = end_f - start_f

    frames = []
    with open(args.raw_path, 'rb') as f:
        for i in range(total_frames if cfg['fpn_mode'] == 'csbc' else end_f):
            fr = crop_roi(OpniRawIO.load_frame(f, hdr, i), roi)
            if fr is None:
                break
            frames.append(fr)

    roi_shape = frames[0].shape
    raw_bits = int(hdr['bit_depth'])

    bs_tbl, bg_cal = None, None
    if cfg['fpn_mode'] == 'csbc':
        proto = FixedPointTracker(
            use_bandpass_filter=True,
            bandpass_type=cfg['filter_type'],
            feature_bits=cfg['feature_bits'],
            feature_shift=cfg['feature_shift'],
            raw_bits=raw_bits,
            roi_shape=roi_shape,
        )
        bs_tbl, bg_cal = FixedPointTracker.calibrate_csbc_table_fixed(
            raw_loader_fn=lambda idx: frames[idx],
            total_frames=len(frames),
            preprocess_int_fn=proto.preprocess_frame_int,
            max_lag=4,
            zero_mean_cov=True,
            return_bg_cal=True,
        )

    tracker_kw = dict(
        search_radius=cfg['search_radius'],
        subpixel_scale=32,
        keyframe_dist=cfg['keyframe_dist'],
        use_corner_filter=(cfg['filter_type'] == 'corner3x3'),
        use_bandpass_filter=(cfg['filter_type'] != 'corner3x3'),
        bandpass_type=cfg['filter_type'],
        feature_bits=cfg['feature_bits'],
        feature_shift=cfg['feature_shift'],
        subpixel_mode=cfg['subpixel_mode'],
        coast_sharp_thd_q8=cfg['coast_sharp_thd'],
        coast_exit_cnt=cfg['coast_exit_cnt'],
        static_bias_table_q8=bs_tbl,
        ae_scalar_mode=cfg['ae_scalar'],
        bg_cal_level=bg_cal,
        online_csbc_mode='off',
        raw_bits=raw_bits,
        roi_shape=roi_shape,
    )

    tr_trace = TracingFixedPointTracker(**tracker_kw)
    tr_vanilla = FixedPointTracker(**tracker_kw)

    # Warm up frames [0 .. start_f - 1]
    for fi in range(start_f):
        r_t, _, _ = tr_trace.step_traced(frames[fi], fi)
        r_v = tr_vanilla.step(frames[fi], fi)
        assert r_t['est_x'] == r_v['est_x'] and r_t['est_y'] == r_v['est_y'], f"Warmup mismatch at frame {fi}"

    init_state = {
        'start_frame': start_f,
        'ref_idx': int(tr_trace.ref_idx),
        'ref_bg_level': int(tr_trace.ref_bg_level),
        'last_dx_q8': int(tr_trace.last_dx_q8),
        'last_dy_q8': int(tr_trace.last_dy_q8),
        'vx_q8': int(tr_trace.vx_q8),
        'vy_q8': int(tr_trace.vy_q8),
        'global_x_q8': int(tr_trace.global_x_q8),
        'global_y_q8': int(tr_trace.global_y_q8),
        'in_coasting': bool(tr_trace.in_coasting),
        'consec_coast': int(tr_trace.consec_coast),
    }
    if start_f > 0 and tr_trace.ref_frame is not None:
        write_frames_hex(
            os.path.join(out_dir, "init_ref_frame.hex"),
            [(tr_trace.ref_idx, tr_trace.ref_frame)],
            cfg['feature_bits'],
        )

    traces = []
    raw_dump = []
    feat_dump = []
    mismatches = 0

    for fi in range(start_f, end_f):
        r_t, tr_row, feat_arr = tr_trace.step_traced(frames[fi], fi)
        r_v = tr_vanilla.step(frames[fi], fi)

        # Bit-exact self-check against vanilla FixedPointTracker.step()
        if (
            r_t['est_x'] != r_v['est_x']
            or r_t['est_y'] != r_v['est_y']
            or r_t['est_dx'] != r_v['est_dx']
            or r_t['est_dy'] != r_v['est_dy']
            or r_t['score'] != r_v['score']
            or r_t['ref_idx'] != r_v['ref_idx']
            or r_t['kf_updated'] != r_v['kf_updated']
            or tr_row['out_dx_q8'] != int(round(r_v['est_dx'] * 256.0))
            or tr_row['out_dy_q8'] != int(round(r_v['est_dy'] * 256.0))
        ):
            mismatches += 1

        traces.append(tr_row)
        raw_dump.append((fi, frames[fi]))
        feat_dump.append((fi, feat_arr))

    fp_stats = tr_trace.get_fixed_point_stats()
    bw_rep = tr_trace.get_bitwidth_report()
    self_check_ok = (mismatches == 0) and (fp_stats['overflow_count'] == 0) and (bw_rep['total_ovf_count'] == 0)

    # 1. Write frame_summary.csv
    cols = [
        'frame_idx', 'ae_sum', 'bg_sum_shr4', 'ae_scale_q8',
        'px', 'py', 'best_score', 'u_idx', 'v_idx', 'recenter',
        'patch_r0c0', 'patch_r0c1', 'patch_r0c2',
        'patch_r1c0', 'patch_r1c1', 'patch_r1c2',
        'patch_r2c0', 'patch_r2c1', 'patch_r2c2',
        'a1', 'a2', 'd_x', 'd_y', 'a5',
        'sx_q5', 'sy_q5', 'dx_q8', 'dy_q8', 'fdx_q8', 'fdy_q8',
        'vx_q8', 'vy_q8', 'is_coasting', 'kf_updated', 'out_dx_q8', 'out_dy_q8',
    ]
    csv_path = os.path.join(out_dir, "frame_summary.csv")
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        w_csv = csv.DictWriter(f, fieldnames=cols)
        w_csv.writeheader()
        w_csv.writerows(traces)

    # 2. Write raw_frames.hex & feat_frames.hex
    write_frames_hex(os.path.join(out_dir, "raw_frames.hex"), raw_dump, raw_bits)
    write_frames_hex(os.path.join(out_dir, "feat_frames.hex"), feat_dump, cfg['feature_bits'])

    # 3. Write config_and_tables.json
    bs_folded = None
    if bs_tbl is not None:
        L = (bs_tbl.shape[0] - 1) // 2
        pairs = build_sym_lag_pairs(L)
        bs_folded = [
            {'idx': idx, 'dy': p1[0], 'dx': p1[1], 'val_q8': int(bs_tbl[p1[0] + L, p1[1] + L])}
            for idx, (p1, _) in enumerate(pairs)
        ]

    cfg_json = {
        'raw_source': os.path.abspath(args.raw_path),
        'profile': args.profile,
        'config': cfg,
        'image_specs': {
            'raw_width_columns': int(w),
            'raw_height_rows': int(h),
            'roi': list(roi) if roi else [0, 0, int(w), int(h)],
            'roi_width_columns': int(roi_shape[1]),
            'roi_height_rows': int(roi_shape[0]),
            'feat_width_columns': int(feat_dump[0][1].shape[1]),
            'feat_height_rows': int(feat_dump[0][1].shape[0]),
            'raw_bits': raw_bits,
            'feature_bits': int(cfg['feature_bits']),
        },
        'export_range': {'start_frame': start_f, 'num_frames': n_export},
        'init_state_before_start_frame': init_state,
        'inv_q16_lut': INV_Q16,
        'bg_cal_level': int(bg_cal) if bg_cal is not None else 0,
        'static_bias_table_41_folded': bs_folded,
        'static_bias_table_full_q8': bs_tbl.tolist() if bs_tbl is not None else None,
        'bitwidth_report': bw_rep,
        'self_check': {
            'mismatches_vs_vanilla': mismatches,
            'fp_overflow_count': int(fp_stats['overflow_count']),
            'bw_total_ovf_count': int(bw_rep['total_ovf_count']),
            'passed': self_check_ok,
        },
    }
    with open(os.path.join(out_dir, "config_and_tables.json"), "w", encoding="utf-8") as f:
        json.dump(cfg_json, f, indent=2, ensure_ascii=False)

    # 4. Write README_VECTOR_FORMAT.md
    write_readme(out_dir, cfg, hdr, roi_shape, feat_dump[0][1].shape, start_f, n_export, self_check_ok)

    print("=" * 80)
    print(f"[RTL EXPORT | profile={args.profile}] Exported {n_export} frames [{start_f}..{end_f - 1}] -> {out_dir}")
    print(f"  RAW={roi_shape[1]}x{roi_shape[0]} (col x row) U{raw_bits} | FEAT={feat_dump[0][1].shape[1]}x{feat_dump[0][1].shape[0]} S{cfg['feature_bits']}>>{cfg['feature_shift']}")
    print(f"  Self-Check vs FixedPointTracker.step(): mismatches={mismatches}, fp_ovf={fp_stats['overflow_count']}, bw_ovf={bw_rep['total_ovf_count']} -> {'PASS' if self_check_ok else 'FAIL'}")
    print("=" * 80)
    if not self_check_ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
