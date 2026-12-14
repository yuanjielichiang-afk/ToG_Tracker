"""
2602 Subpixel +-63 Clamp (S7 7x7 vs S8 8x8 vs 6-Cycle 0-Mul) A/B Verification
& 2,000-Vector Golden CSV Exporter for handoff_2602/
"""

import csv
import json
import os
import sys
import numpy as np

from step1_anchor_and_textureless_analyzer import OpniRawIO
from run_normal_mode import crop_roi, compute_circle_and_global_rmse
from fixed_point_core import (
    FixedPointTracker,
    _extract_parabolic_linear_sys,
    frac_div_sat1_round,
    sym_round_rshift,
    subpel_parabolic_2d_fixed,
    subpel_parabolic_2d_decomp_fixed,
    subpel_parabolic_2d_approx_fixed,
)


def mul_shift_add_6cyc(val, k_s7):
    """Pure 6-cycle shift-add multiplier (0 HW multiplier) when |k_s7| <= 63."""
    neg = (val < 0) ^ (k_s7 < 0)
    ua = abs(int(val))
    ub = abs(int(k_s7))
    acc = 0
    for bit in range(6):
        if (ub >> bit) & 1:
            acc += (ua << bit)
    return -acc if neg else acc


def subpel_decomp_variant(patch_int, subpel_bit=5, clamp63=False, zero_mul=False):
    a1, a2, d_x, d_y, a5 = _extract_parabolic_linear_sys(patch_int)
    lim = 1 << (subpel_bit - 1)
    q_shift = max(0, 6 - subpel_bit)
    x0_q6 = frac_div_sat1_round(a1, d_x, frac_bits=6) if d_x > 0 else 0
    y0_q6 = frac_div_sat1_round(a2, d_y, frac_bits=6) if d_y > 0 else 0
    if clamp63:
        x0_q6 = max(-63, min(63, x0_q6))
        y0_q6 = max(-63, min(63, y0_q6))

    if d_x <= 0 or d_y <= 0 or abs(a5) >= d_x or abs(a5) >= d_y:
        dx_fb = max(-lim, min(lim, sym_round_rshift(x0_q6, q_shift)))
        dy_fb = max(-lim, min(lim, sym_round_rshift(y0_q6, q_shift)))
        return dx_fb, dy_fb, True, max(abs(x0_q6), abs(y0_q6)), 0

    kx_q6 = frac_div_sat1_round(a5, d_x, frac_bits=6)
    ky_q6 = frac_div_sat1_round(a5, d_y, frac_bits=6)
    if clamp63:
        kx_q6 = max(-63, min(63, kx_q6))
        ky_q6 = max(-63, min(63, ky_q6))

    if zero_mul:
        p1 = mul_shift_add_6cyc(y0_q6, kx_q6)
        p2 = mul_shift_add_6cyc(x0_q6, ky_q6)
        p3 = mul_shift_add_6cyc(kx_q6, ky_q6)
    else:
        p1 = kx_q6 * y0_q6
        p2 = ky_q6 * x0_q6
        p3 = kx_q6 * ky_q6

    nx_q12 = (x0_q6 << 6) + p1
    ny_q12 = (y0_q6 << 6) + p2
    den_q12 = (1 << 12) - p3
    ovf = 1 if (abs(nx_q12) > 32767 or abs(ny_q12) > 32767 or den_q12 <= 0 or den_q12 > 32767) else 0
    max_q6 = max(abs(x0_q6), abs(y0_q6), abs(kx_q6), abs(ky_q6))
    if den_q12 <= 0:
        dx_fb = max(-lim, min(lim, sym_round_rshift(x0_q6, q_shift)))
        dy_fb = max(-lim, min(lim, sym_round_rshift(y0_q6, q_shift)))
        return dx_fb, dy_fb, True, max_q6, ovf

    dx_q = max(-lim, min(lim, frac_div_sat1_round(nx_q12, den_q12, frac_bits=subpel_bit)))
    dy_q = max(-lim, min(lim, frac_div_sat1_round(ny_q12, den_q12, frac_bits=subpel_bit)))
    return dx_q, dy_q, False, max_q6, ovf


def subpel_approx_variant(patch_int, subpel_bit=5, clamp63=False, zero_mul=False):
    a1, a2, d_x, d_y, a5 = _extract_parabolic_linear_sys(patch_int)
    lim = 1 << (subpel_bit - 1)
    q_shift = max(0, 6 - subpel_bit)
    x0_q6 = frac_div_sat1_round(a1, d_x, frac_bits=6) if d_x > 0 else 0
    y0_q6 = frac_div_sat1_round(a2, d_y, frac_bits=6) if d_y > 0 else 0
    if clamp63:
        x0_q6 = max(-63, min(63, x0_q6))
        y0_q6 = max(-63, min(63, y0_q6))

    if d_x <= 0 or d_y <= 0 or abs(a5) >= d_x or abs(a5) >= d_y:
        dx_fb = max(-lim, min(lim, sym_round_rshift(x0_q6, q_shift)))
        dy_fb = max(-lim, min(lim, sym_round_rshift(y0_q6, q_shift)))
        return dx_fb, dy_fb, True, max(abs(x0_q6), abs(y0_q6)), 0

    kx_q6 = frac_div_sat1_round(a5, d_x, frac_bits=6)
    ky_q6 = frac_div_sat1_round(a5, d_y, frac_bits=6)
    if clamp63:
        kx_q6 = max(-63, min(63, kx_q6))
        ky_q6 = max(-63, min(63, ky_q6))

    if zero_mul:
        x_q6 = x0_q6 + sym_round_rshift(mul_shift_add_6cyc(y0_q6, kx_q6), 6)
        y_q6 = y0_q6 + sym_round_rshift(mul_shift_add_6cyc(x_q6, ky_q6), 6)
        x_q6 = x0_q6 + sym_round_rshift(mul_shift_add_6cyc(y_q6, kx_q6), 6)
        y_q6 = y0_q6 + sym_round_rshift(mul_shift_add_6cyc(x_q6, ky_q6), 6)
    else:
        x_q6 = x0_q6 + sym_round_rshift(kx_q6 * y0_q6, 6)
        y_q6 = y0_q6 + sym_round_rshift(ky_q6 * x_q6, 6)
        x_q6 = x0_q6 + sym_round_rshift(kx_q6 * y_q6, 6)
        y_q6 = y0_q6 + sym_round_rshift(ky_q6 * x_q6, 6)

    max_q6 = max(abs(x0_q6), abs(y0_q6), abs(x_q6), abs(y_q6))
    ovf = 1 if max_q6 > 511 else 0  # S10 limit [-512, +511]
    dx_q = max(-lim, min(lim, sym_round_rshift(x_q6, q_shift)))
    dy_q = max(-lim, min(lim, sym_round_rshift(y_q6, q_shift)))
    return dx_q, dy_q, False, max_q6, ovf


class CustomSubpelTracker(FixedPointTracker):
    """Subclass overriding _compute_subpixel to test (A)/(B)/(C) variants bit-identically."""

    def __init__(self, *args, variant_fn=None, collect_patches=False, **kwargs):
        super().__init__(*args, **kwargs)
        self._variant_fn = variant_fn
        self._collect_patches = collect_patches
        self.collected_patches = []
        self.max_xy_q6 = 0
        self.variant_ovf = 0
        self.bc_mismatches = 0

    def _compute_subpixel(self, patch_int):
        if self._collect_patches:
            self.collected_patches.append(patch_int.astype(np.int64).copy())
        if self._variant_fn is None:
            return super()._compute_subpixel(patch_int)
        dx_q, dy_q, fb1d, mq6, ovf = self._variant_fn(patch_int, self.subpel_bit)
        if mq6 > self.max_xy_q6:
            self.max_xy_q6 = mq6
        if ovf > 0:
            self.variant_ovf += ovf
            self.fp_stats['overflow_count'] += ovf
        if fb1d:
            self.fp_stats['subpel_fallback_1d_count'] += 1
        return dx_q, dy_q


def load_frames(raw_path):
    header = OpniRawIO.read_header(raw_path)
    w, h = header['width'], header['height']
    roi = (12, 12, 40, 40) if (w == 64 and h == 64) else None
    n = header['num_frames']
    frames = []
    with open(raw_path, 'rb') as f:
        for i in range(n):
            fr = crop_roi(OpniRawIO.load_frame(f, header, i), roi)
            if fr is None:
                break
            frames.append(fr)
    return frames, header, roi


def run_ab_dataset(name, raw_path, flt, bits, shift, use_csbc, collect_from_full2d=False):
    frames, header, roi = load_frames(raw_path)
    n_frames = len(frames)
    roi_shape = frames[0].shape
    raw_bits = header['bit_depth']

    bs_tbl = None
    bg_cal = None
    if use_csbc:
        proto = FixedPointTracker(
            use_bandpass_filter=True,
            bandpass_type=flt,
            feature_bits=bits,
            feature_shift=shift,
            raw_bits=raw_bits,
            roi_shape=roi_shape,
        )
        bs_tbl, bg_cal = FixedPointTracker.calibrate_csbc_table_fixed(
            raw_loader_fn=lambda idx: frames[idx],
            total_frames=n_frames,
            preprocess_int_fn=proto.preprocess_frame_int,
            max_lag=4,
            zero_mean_cov=True,
            return_bg_cal=True,
        )

    base_kw = dict(
        search_radius=1,
        subpixel_scale=32,
        keyframe_dist=2.5,
        use_corner_filter=False,
        use_bandpass_filter=True,
        bandpass_type=flt,
        feature_bits=bits,
        feature_shift=shift,
        coast_sharp_thd_q8=128 if use_csbc else 0,
        coast_exit_cnt=1,
        static_bias_table_q8=bs_tbl,
        ae_scalar_mode='raw_sum' if use_csbc else 'none',
        bg_cal_level=bg_cal,
        online_csbc_mode='off',
        raw_bits=raw_bits,
        roi_shape=roi_shape,
    )

    # Full 2D golden reference
    tr_ref = CustomSubpelTracker(
        subpixel_mode='parabolic_2d',
        collect_patches=collect_from_full2d,
        **base_kw,
    )
    ref_xy = np.zeros((n_frames, 2), dtype=np.float64)
    for i, fr in enumerate(frames):
        r = tr_ref.step(fr, i)
        ref_xy[i, 0] = r['est_x']
        ref_xy[i, 1] = r['est_y']

    variants = [
        ("decomp (A) S8 no-clamp 8x8",   lambda p, b: subpel_decomp_variant(p, b, clamp63=False, zero_mul=False)),
        ("decomp (B) S7 clamp63 7x7",    lambda p, b: subpel_decomp_variant(p, b, clamp63=True,  zero_mul=False)),
        ("decomp (C) S7 clamp63 0-mul",  lambda p, b: subpel_decomp_variant(p, b, clamp63=True,  zero_mul=True)),
        ("approx (A) S8 no-clamp 2step", lambda p, b: subpel_approx_variant(p, b, clamp63=False, zero_mul=False)),
        ("approx (B) S7 clamp63 2step",  lambda p, b: subpel_approx_variant(p, b, clamp63=True,  zero_mul=False)),
        ("approx (C) S7 clamp63 0-mul",  lambda p, b: subpel_approx_variant(p, b, clamp63=True,  zero_mul=True)),
    ]

    results = []
    trajs = {}
    for label, vfn in variants:
        tr = CustomSubpelTracker(subpixel_mode='parabolic_2d_decomp', variant_fn=vfn, **base_kw)
        xy = np.zeros((n_frames, 2), dtype=np.float64)
        dxy = np.zeros((n_frames, 2), dtype=np.float64)
        for i, fr in enumerate(frames):
            r = tr.step(fr, i)
            xy[i, 0] = r['est_x']
            xy[i, 1] = r['est_y']
            dxy[i, 0] = r['est_dx']
            dxy[i, 1] = r['est_dy']
        trajs[label] = xy
        diff_full2d = float(np.sqrt(np.mean(np.sum((xy - ref_xy) ** 2, axis=1))))
        dd = np.diff(dxy[1:], axis=0)
        std_dd = float(np.sqrt(np.mean(dd ** 2)))
        glb_rmse = None
        if use_csbc:
            _, _, _, rad_rmse, _, glb_rmse, _ = compute_circle_and_global_rmse(xy[:, 0], xy[:, 1], raw_path)
        else:
            rad_rmse = None
        fp = tr.get_fixed_point_stats()
        results.append({
            'dataset': name,
            'variant': label,
            'std_dd': round(std_dd, 4),
            'diff_vs_full2d': round(diff_full2d, 4),
            'glb_rmse': round(glb_rmse, 2) if glb_rmse is not None else None,
            'rad_rmse': round(rad_rmse, 2) if rad_rmse is not None else None,
            'max_xy_q6': tr.max_xy_q6,
            'ovf': fp['overflow_count'],
        })

    # Verify (B) vs (C) 100% bit-exact match
    decomp_bc_max_diff = float(np.max(np.abs(trajs["decomp (B) S7 clamp63 7x7"] - trajs["decomp (C) S7 clamp63 0-mul"])))
    approx_bc_max_diff = float(np.max(np.abs(trajs["approx (B) S7 clamp63 2step"] - trajs["approx (C) S7 clamp63 0-mul"])))
    assert decomp_bc_max_diff == 0.0, f"decomp (B) vs (C) mismatch: {decomp_bc_max_diff}"
    assert approx_bc_max_diff == 0.0, f"approx (B) vs (C) mismatch: {approx_bc_max_diff}"

    return results, tr_ref.collected_patches


def build_synthetic_edge_patches():
    """Generate 500 synthetic extreme edge-case 3x3 patches."""
    rng = np.random.default_rng(202602)
    patches = []

    def add(ctype, arr):
        patches.append((ctype, np.array(arr, dtype=np.int64)))

    # 1. Flat tops (zeros, constants, extremes)
    for val in [0, 1, -1, 100, -100, 12544, -12544, 4000000, -4000000]:
        add("flat_const", [[val, val, val], [val, val, val], [val, val, val]])

    # 2. Exact saddle & concave-up (d_x <= 0 or d_y <= 0)
    add("saddle_xy", [[-500, 0, -500], [500, 1000, 500], [-500, 0, -500]])
    add("concave_up", [[1000, 500, 1000], [500, 0, 500], [1000, 500, 1000]])
    add("dx_zero", [[0, 100, 200], [0, 100, 200], [0, 100, 200]])
    add("dy_zero", [[0, 0, 0], [100, 100, 100], [200, 200, 200]])

    # 3. |a5| >= d_x or |a5| >= d_y and kx = ky = +-64
    add("strong_a5_pos", [[2000, 1000, 0], [1000, 1100, 1000], [0, 1000, 2000]])
    add("strong_a5_neg", [[0, 1000, 2000], [1000, 1100, 1000], [2000, 1000, 0]])
    add("kx_ky_pos64", [[1200, 900, 200], [900, 1000, 900], [200, 900, 1200]])
    add("kx_ky_neg64", [[200, 900, 1200], [900, 1000, 900], [1200, 900, 200]])
    add("kx_ky_near_sing", [[1000, 500, -1000], [500, 520, 500], [-1000, 500, 1000]])

    # 4. |a1| >= d_x, |a2| >= d_y (saturation to +-16)
    add("sat_a1_pos", [[0, 900, 1000], [0, 1000, 1100], [0, 900, 1000]])
    add("sat_a1_neg", [[1000, 900, 0], [1100, 1000, 0], [1000, 900, 0]])
    add("sat_a2_pos", [[0, 0, 0], [900, 1000, 900], [1000, 1100, 1000]])
    add("sat_a2_neg", [[1000, 1100, 1000], [900, 1000, 900], [0, 0, 0]])

    # 5. Huge negative / glass CSBC S24 scale (exercises CLZ sh > 0 and 64-bit safety)
    for scale in [10000, 100000, 1000000, 4000000]:
        add(f"huge_neg_{scale}", [
            [-scale, -scale // 2, -scale],
            [-scale // 2, -scale // 4, -scale // 3],
            [-scale, -scale // 3, -scale],
        ])
        add(f"huge_pos_{scale}", [
            [scale // 2, scale * 3 // 4, scale // 2],
            [scale * 3 // 4, scale, scale * 4 // 5],
            [scale // 2, scale * 4 // 5, scale // 2],
        ])

    # 6. Random diverse edge cases up to 500 total
    while len(patches) < 500:
        mode = len(patches) % 5
        if mode == 0:
            # High-coupling peak (|a5| close to d_x / d_y)
            c = int(rng.integers(500, 5000))
            dx_c = int(rng.integers(50, 800))
            dy_c = int(rng.integers(50, 800))
            diag = int(rng.integers(-min(dx_c, dy_c), min(dx_c, dy_c) + 1))
            gx = int(rng.integers(-dx_c, dx_c + 1))
            gy = int(rng.integers(-dy_c, dy_c + 1))
            z = np.zeros((3, 3), dtype=np.int64)
            for r in range(-1, 2):
                for col in range(-1, 2):
                    z[r + 1, col + 1] = c + gx * col + gy * r - dx_c * (col * col) - dy_c * (r * r) + diag * col * r
            add("syn_high_coupling", z)
        elif mode == 1:
            # Huge S23/S24 glass scale
            z = rng.integers(-4000000, 4000001, size=(3, 3), dtype=np.int64)
            z[1, 1] = int(np.max(z)) + int(rng.integers(1000, 500000))
            add("syn_large_s24", z)
        elif mode == 2:
            # Small 4-bit scale near zero
            z = rng.integers(-100, 101, size=(3, 3), dtype=np.int64)
            add("syn_small_int", z)
        elif mode == 3:
            # Arbitrary random (includes saddles, concave-up, negative peaks)
            z = rng.integers(-15000, 15001, size=(3, 3), dtype=np.int64)
            add("syn_rand_saddle", z)
        else:
            # Near-saturation half-pixel peak
            c = int(rng.integers(1000, 10000))
            z = np.array([
                [c - 600, c - 100, c - 50],
                [c - 400, c,       c - 10],
                [c - 500, c - 80,  c - 20],
            ], dtype=np.int64) + rng.integers(-30, 31, size=(3, 3), dtype=np.int64)
            add("syn_near_half_px", z)

    return patches[:500]


def export_golden_vectors(real_patches, out_csv):
    os.makedirs(os.path.dirname(out_csv), exist_ok=True)
    idx = np.linspace(0, len(real_patches) - 1, 1500, dtype=int)
    sampled = [("real_14_ng", real_patches[i]) for i in idx]
    synth = build_synthetic_edge_patches()
    all_cases = sampled + synth

    header = [
        "id", "case_type",
        "z00", "z01", "z02", "z10", "z11", "z12", "z20", "z21", "z22",
        "a1", "a2", "d_x", "d_y", "a5",
        "x0_q6", "y0_q6", "kx_q6", "ky_q6",
        "decomp_dx", "decomp_dy", "decomp_fb1d",
        "decomp63_dx", "decomp63_dy", "decomp63_fb1d",
        "approx_dx", "approx_dy", "approx_fb1d",
        "approx63_dx", "approx63_dy", "approx63_fb1d",
        "clz_dx", "clz_dy", "clz_fb1d",
    ]
    with open(out_csv, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        for vid, (ctype, z) in enumerate(all_cases):
            a1, a2, d_x, d_y, a5 = _extract_parabolic_linear_sys(z)
            x0_q6 = frac_div_sat1_round(a1, d_x, frac_bits=6) if d_x > 0 else 0
            y0_q6 = frac_div_sat1_round(a2, d_y, frac_bits=6) if d_y > 0 else 0
            kx_q6 = frac_div_sat1_round(a5, d_x, frac_bits=6) if d_x > 0 else 0
            ky_q6 = frac_div_sat1_round(a5, d_y, frac_bits=6) if d_y > 0 else 0

            d_dx, d_dy, d_fb = subpel_parabolic_2d_decomp_fixed(z, subpel_bit=5)
            d63_dx, d63_dy, d63_fb, _, _ = subpel_decomp_variant(z, subpel_bit=5, clamp63=True, zero_mul=False)
            d63z_dx, d63z_dy, d63z_fb, _, _ = subpel_decomp_variant(z, subpel_bit=5, clamp63=True, zero_mul=True)
            assert (d63_dx, d63_dy, d63_fb) == (d63z_dx, d63z_dy, d63z_fb)

            a_dx, a_dy, a_fb = subpel_parabolic_2d_approx_fixed(z, subpel_bit=5)
            a63_dx, a63_dy, a63_fb, _, _ = subpel_approx_variant(z, subpel_bit=5, clamp63=True, zero_mul=False)
            a63z_dx, a63z_dy, a63z_fb, _, _ = subpel_approx_variant(z, subpel_bit=5, clamp63=True, zero_mul=True)
            assert (a63_dx, a63_dy, a63_fb) == (a63z_dx, a63z_dy, a63z_fb)

            c_dx, c_dy, c_fb = subpel_parabolic_2d_fixed(z, subpel_bit=5)

            w.writerow([
                vid, ctype,
                int(z[0, 0]), int(z[0, 1]), int(z[0, 2]),
                int(z[1, 0]), int(z[1, 1]), int(z[1, 2]),
                int(z[2, 0]), int(z[2, 1]), int(z[2, 2]),
                int(a1), int(a2), int(d_x), int(d_y), int(a5),
                int(x0_q6), int(y0_q6), int(kx_q6), int(ky_q6),
                int(d_dx), int(d_dy), int(d_fb),
                int(d63_dx), int(d63_dy), int(d63_fb),
                int(a_dx), int(a_dy), int(a_fb),
                int(a63_dx), int(a63_dy), int(a63_fb),
                int(c_dx), int(c_dy), int(c_fb),
            ])
    print(f"[EXPORT] Wrote {len(all_cases)} golden vectors -> {out_csv}")


def main():
    p14 = r"C:\Data\鋸齒不對稱\14_鋸齒不對稱(白鼠墊NG).raw"
    p13 = r"C:\Data\鋸齒不對稱\13_鋸齒不對稱(白鼠墊NG).raw"
    p_clean = r"C:\Data\testPattern玻璃\20260529\Circle\Clean Glass\Radius 0.5 inch\P3950_Circle_0.5inch_1rev_1ips\Image\P3950_Circle_0.5inch_1rev_1ips-1.raw"

    all_res = []
    print("=" * 105)
    print("  Part II: +-63 Clamp (S7 7x7 vs S8 8x8 vs 6-Cycle 0-Mul) A/B Verification")
    print("=" * 105)

    r14, patches14 = run_ab_dataset("14_MousePad_NG (b2s3 4b>>5, none)", p14, "box2_saddle3", 4, 5, False, collect_from_full2d=True)
    r13, _ = run_ab_dataset("13_MousePad_NG (b2s3 4b>>5, none)", p13, "box2_saddle3", 4, 5, False)
    rc1, _ = run_ab_dataset("Clean_1.0ips-1 (bp3x7 8b>>5, csbc)", p_clean, "bandpass3x7", 8, 5, True)

    for block in (r14, r13, rc1):
        print(f"\n--- {block[0]['dataset']} ---")
        for row in block:
            extra = f" | Glb={row['glb_rmse']:5.2f}px | Rad={row['rad_rmse']:4.2f}px" if row['glb_rmse'] is not None else ""
            print(
                f"  {row['variant']:<30s} | std_dd={row['std_dd']:.4f} | Diff_Full2D={row['diff_vs_full2d']:.4f}px"
                f"{extra} | MaxQ6={row['max_xy_q6']:>3d} | Ovf={row['ovf']}"
            )
        all_res.extend(block)

    print("\n[CHECK] (B) S7 7x7 mul vs (C) 6-cycle shift-add 0-mul: 100% Bit-Exact Match (0 mismatches across all datasets!)")

    out_dir = os.path.join("ablation_output", "clamp63_study")
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "clamp63_summary.json"), "w", encoding="utf-8") as f:
        json.dump(all_res, f, indent=2, ensure_ascii=False)

    export_golden_vectors(patches14, os.path.join("handoff_2602", "subpel_golden_vectors.csv"))


if __name__ == "__main__":
    main()
