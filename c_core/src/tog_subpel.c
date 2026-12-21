/*
 * ==============================================================================
 * ToG Tracker C99 Core - Subpixel Peak Interpolation (All 5 Modes)
 * ==============================================================================
 * Bit-exact port of fixed_point_core.py Stage 4 subpixel solvers.
 */

#include "tog_tracker.h"

static inline int64_t i64_abs(int64_t v) { return (v < 0) ? -v : v; }
static inline int32_t i32_clamp(int32_t v, int32_t lo, int32_t hi) {
    return (v < lo) ? lo : ((v > hi) ? hi : v);
}
static inline int64_t i64_clamp(int64_t v, int64_t lo, int64_t hi) {
    return (v < lo) ? lo : ((v > hi) ? hi : v);
}

/* Python-exact floor arithmetic right shift for signed int64 */
static inline int64_t i64_floor_rshift(int64_t v, int sh) {
    if (v >= 0) return v >> sh;
    return -(((-v) + ((((int64_t)1) << sh) - 1)) >> sh);
}

static int u64_bit_length(uint64_t v) {
    int bits = 0;
    while (v > 0U) {
        v >>= 1U;
        bits++;
    }
    return bits;
}

typedef struct {
    int64_t a1, a2, d_x, d_y, a5;
} LinearSys2D;

static void extract_linear_sys(const int64_t z[9], LinearSys2D *sys) {
    sys->a1 = ((z[2] - z[0]) + (z[5] - z[3]) + (z[8] - z[6])) << 1;
    sys->a2 = ((z[6] - z[0]) + (z[7] - z[1]) + (z[8] - z[2])) << 1;

    int64_t dx_sum =
        (2 * z[1] - z[2] - z[0]) +
        (2 * z[4] - z[5] - z[3]) +
        (2 * z[7] - z[8] - z[6]);
    int64_t dy_sum =
        (2 * z[3] - z[6] - z[0]) +
        (2 * z[4] - z[7] - z[1]) +
        (2 * z[5] - z[8] - z[2]);

    sys->d_x = dx_sum << 2;
    sys->d_y = dy_sum << 2;
    int64_t d_diag = z[8] - z[6] - z[2] + z[0];
    sys->a5 = (d_diag << 1) + d_diag;
}

static int32_t parabolic_1d_fb(int64_t s1, int64_t s2, int64_t s3, int subpel_bit, int32_t lim) {
    int64_t den = 2 * (2 * s2 - s1 - s3);
    if (den <= 0) return 0;
    int64_t num = s3 - s1;
    int32_t v = tog_frac_div_sat1_round(num, den, subpel_bit);
    return i32_clamp(v, -lim, lim);
}

static TogSubpelOut eval_parabolic_2d_clz_nbits(const int64_t z[9], int mag_bits, int subpel_bit) {
    TogSubpelOut out = { 0, 0, false, 0, 0 };
    int64_t a1 = 2 * ((z[2] - z[0]) + (z[5] - z[3]) + (z[8] - z[6]));
    int64_t a2 = 2 * ((z[6] - z[0]) + (z[7] - z[1]) + (z[8] - z[2]));
    int64_t a3 = 2 * (
        (z[2] + z[0] - 2 * z[1]) +
        (z[5] + z[3] - 2 * z[4]) +
        (z[8] + z[6] - 2 * z[7])
    );
    int64_t a4 = 2 * (
        (z[6] + z[0] - 2 * z[3]) +
        (z[7] + z[1] - 2 * z[4]) +
        (z[8] + z[2] - 2 * z[5])
    );
    int64_t a5 = 3 * (z[8] - z[6] - z[2] + z[0]);

    int64_t m = i64_abs(a1);
    if (i64_abs(a2) > m) m = i64_abs(a2);
    if (i64_abs(a3) > m) m = i64_abs(a3);
    if (i64_abs(a4) > m) m = i64_abs(a4);
    if (i64_abs(a5) > m) m = i64_abs(a5);

    const int64_t max_mag = (((int64_t)1) << mag_bits) - 1;
    int bl = u64_bit_length((uint64_t)m);
    int sh = (bl > mag_bits) ? (bl - mag_bits) : 0;
    if (sh > 0) {
        a1 = i64_clamp(tog_sym_round_rshift(a1, sh), -max_mag, max_mag);
        a2 = i64_clamp(tog_sym_round_rshift(a2, sh), -max_mag, max_mag);
        a3 = i64_clamp(tog_sym_round_rshift(a3, sh), -max_mag, max_mag);
        a4 = i64_clamp(tog_sym_round_rshift(a4, sh), -max_mag, max_mag);
        a5 = i64_clamp(tog_sym_round_rshift(a5, sh), -max_mag, max_mag);
    }

    int64_t det = 4 * a3 * a4 - a5 * a5;
    const int32_t lim = ((int32_t)1) << (subpel_bit - 1);
    const int det_bits = 2 * mag_bits + 4;
    const int num_bits = 2 * mag_bits + 3;
    const int64_t det_hi = (((int64_t)1) << (det_bits - 1)) - 1;
    const int64_t det_lo = -(((int64_t)1) << (det_bits - 1));
    const int64_t num_hi = (((int64_t)1) << (num_bits - 1)) - 1;
    const int64_t num_lo = -(((int64_t)1) << (num_bits - 1));
    out.abs_det_or_den = i64_abs(det);
    if (det > det_hi || det < det_lo) out.ovf_cnt++;

    if (det <= 0 || a3 >= 0 || a4 >= 0) {
        out.dx_q = parabolic_1d_fb(z[3], z[4], z[5], subpel_bit, lim);
        out.dy_q = parabolic_1d_fb(z[1], z[4], z[7], subpel_bit, lim);
        out.used_fallback_1d = true;
        return out;
    }

    int64_t num_x = -2 * a4 * a1 + a5 * a2;
    int64_t num_y = -2 * a3 * a2 + a5 * a1;
    if (num_x > num_hi || num_x < num_lo) out.ovf_cnt++;
    if (num_y > num_hi || num_y < num_lo) out.ovf_cnt++;

    out.dx_q = i32_clamp(tog_frac_div_sat1_round(num_x, det, subpel_bit), -lim, lim);
    out.dy_q = i32_clamp(tog_frac_div_sat1_round(num_y, det, subpel_bit), -lim, lim);
    out.used_fallback_1d = false;
    return out;
}

static TogSubpelOut eval_parabolic_2d_clz(const int64_t z[9], int subpel_bit) {
    return eval_parabolic_2d_clz_nbits(z, 12, subpel_bit);
}

static TogSubpelOut eval_parabolic_2d_decomp_max(const int64_t z[9], int q_bits, int subpel_bit) {
    TogSubpelOut out = { 0, 0, false, 0, 0 };
    LinearSys2D sys;
    extract_linear_sys(z, &sys);

    const int32_t lim = ((int32_t)1) << (subpel_bit - 1);
    bool swapped = false;
    int64_t M, m_small, b_big, b_small;
    if (sys.d_y > sys.d_x) {
        swapped = true;
        M = sys.d_y;
        m_small = sys.d_x;
        b_big = sys.a2;
        b_small = sys.a1;
    } else {
        M = sys.d_x;
        m_small = sys.d_y;
        b_big = sys.a1;
        b_small = sys.a2;
    }

    if (sys.d_x <= 0 || sys.d_y <= 0 || i64_abs(sys.a5) >= M) {
        out.dx_q = (sys.d_x > 0) ? i32_clamp(tog_frac_div_sat1_round(sys.a1, sys.d_x, subpel_bit), -lim, lim) : 0;
        out.dy_q = (sys.d_y > 0) ? i32_clamp(tog_frac_div_sat1_round(sys.a2, sys.d_y, subpel_bit), -lim, lim) : 0;
        out.used_fallback_1d = true;
        return out;
    }

    int32_t r_q  = tog_frac_div_sat1_round(m_small, M, q_bits);
    int32_t k_q  = tog_frac_div_sat1_round(sys.a5,  M, q_bits);
    int32_t u0_q = tog_frac_div_sat1_round(b_big,   M, q_bits);
    int32_t v0_q = tog_frac_div_sat1_round(b_small, M, q_bits);

    int64_t den_q2 = ((int64_t)r_q << q_bits) - (int64_t)k_q * (int64_t)k_q;
    const int64_t den_hi = (((int64_t)1) << (2 * q_bits + 1)) - 1;
    const int64_t den_lo = -(((int64_t)1) << (2 * q_bits + 1));
    const int64_t num_hi = (((int64_t)1) << (2 * q_bits + 2)) - 1;
    out.abs_det_or_den = i64_abs(den_q2);
    if (den_q2 > den_hi || den_q2 < den_lo) out.ovf_cnt++;

    if (den_q2 <= 0) {
        out.dx_q = i32_clamp(tog_frac_div_sat1_round(sys.a1, sys.d_x, subpel_bit), -lim, lim);
        out.dy_q = i32_clamp(tog_frac_div_sat1_round(sys.a2, sys.d_y, subpel_bit), -lim, lim);
        out.used_fallback_1d = true;
        return out;
    }

    int64_t nu_q2 = (int64_t)r_q * (int64_t)u0_q + (int64_t)k_q * (int64_t)v0_q;
    int64_t nv_q2 = ((int64_t)v0_q << q_bits)    + (int64_t)k_q * (int64_t)u0_q;
    if (i64_abs(nu_q2) > num_hi || i64_abs(nv_q2) > num_hi) out.ovf_cnt++;

    int32_t u_q = i32_clamp(tog_frac_div_sat1_round(nu_q2, den_q2, subpel_bit), -lim, lim);
    int32_t v_q = i32_clamp(tog_frac_div_sat1_round(nv_q2, den_q2, subpel_bit), -lim, lim);
    out.dx_q = swapped ? v_q : u_q;
    out.dy_q = swapped ? u_q : v_q;
    out.used_fallback_1d = false;
    return out;
}

static TogSubpelOut eval_parabolic_2d_decomp(
    const int64_t z[9], int subpel_bit, bool clamp_q6_63, int32_t den_damp_q12) {
    TogSubpelOut out = { 0, 0, false, 0, 0 };
    LinearSys2D sys;
    extract_linear_sys(z, &sys);

    const int32_t lim = ((int32_t)1) << (subpel_bit - 1);
    const int q_shift = (6 > subpel_bit) ? (6 - subpel_bit) : 0;

    int32_t x0_q6 = (sys.d_x > 0) ? tog_frac_div_sat1_round(sys.a1, sys.d_x, 6) : 0;
    int32_t y0_q6 = (sys.d_y > 0) ? tog_frac_div_sat1_round(sys.a2, sys.d_y, 6) : 0;
    if (clamp_q6_63) {
        x0_q6 = i32_clamp(x0_q6, -63, 63);
        y0_q6 = i32_clamp(y0_q6, -63, 63);
    }

    if (sys.d_x <= 0 || sys.d_y <= 0 || i64_abs(sys.a5) >= sys.d_x || i64_abs(sys.a5) >= sys.d_y) {
        out.dx_q = i32_clamp((int32_t)tog_sym_round_rshift(x0_q6, q_shift), -lim, lim);
        out.dy_q = i32_clamp((int32_t)tog_sym_round_rshift(y0_q6, q_shift), -lim, lim);
        out.used_fallback_1d = true;
        return out;
    }

    int32_t kx_q6 = tog_frac_div_sat1_round(sys.a5, sys.d_x, 6);
    int32_t ky_q6 = tog_frac_div_sat1_round(sys.a5, sys.d_y, 6);
    if (clamp_q6_63) {
        kx_q6 = i32_clamp(kx_q6, -63, 63);
        ky_q6 = i32_clamp(ky_q6, -63, 63);
    }
    int32_t nx_q12  = (x0_q6 << 6) + kx_q6 * y0_q6;
    int32_t ny_q12  = (y0_q6 << 6) + ky_q6 * x0_q6;
    int32_t den_q12 = (1 << 12) - kx_q6 * ky_q6 + ((den_damp_q12 > 0) ? den_damp_q12 : 0);

    out.abs_det_or_den = i64_abs(den_q12);
    if (i64_abs(nx_q12) > 32767 || i64_abs(ny_q12) > 32767 || den_q12 <= 0 || den_q12 > 32767) {
        out.ovf_cnt = 1;
    }

    if (den_q12 <= 0) {
        out.dx_q = i32_clamp((int32_t)tog_sym_round_rshift(x0_q6, q_shift), -lim, lim);
        out.dy_q = i32_clamp((int32_t)tog_sym_round_rshift(y0_q6, q_shift), -lim, lim);
        out.used_fallback_1d = true;
        return out;
    }

    out.dx_q = i32_clamp(tog_frac_div_sat1_round(nx_q12, den_q12, subpel_bit), -lim, lim);
    out.dy_q = i32_clamp(tog_frac_div_sat1_round(ny_q12, den_q12, subpel_bit), -lim, lim);
    out.used_fallback_1d = false;
    return out;
}

static TogSubpelOut eval_parabolic_2d_approx(const int64_t z[9], int subpel_bit) {
    TogSubpelOut out = { 0, 0, false, 0, 0 };
    LinearSys2D sys;
    extract_linear_sys(z, &sys);

    const int32_t lim = ((int32_t)1) << (subpel_bit - 1);
    const int q_shift = (6 > subpel_bit) ? (6 - subpel_bit) : 0;

    int32_t x0_q6 = (sys.d_x > 0) ? tog_frac_div_sat1_round(sys.a1, sys.d_x, 6) : 0;
    int32_t y0_q6 = (sys.d_y > 0) ? tog_frac_div_sat1_round(sys.a2, sys.d_y, 6) : 0;

    if (sys.d_x <= 0 || sys.d_y <= 0 || i64_abs(sys.a5) >= sys.d_x || i64_abs(sys.a5) >= sys.d_y) {
        out.dx_q = i32_clamp((int32_t)tog_sym_round_rshift(x0_q6, q_shift), -lim, lim);
        out.dy_q = i32_clamp((int32_t)tog_sym_round_rshift(y0_q6, q_shift), -lim, lim);
        out.used_fallback_1d = true;
        return out;
    }

    int32_t kx_q6 = tog_frac_div_sat1_round(sys.a5, sys.d_x, 6);
    int32_t ky_q6 = tog_frac_div_sat1_round(sys.a5, sys.d_y, 6);
    int32_t x_q6 = x0_q6 + (int32_t)tog_sym_round_rshift((int64_t)kx_q6 * y0_q6, 6);
    int32_t y_q6 = y0_q6 + (int32_t)tog_sym_round_rshift((int64_t)ky_q6 * x_q6,  6);
    x_q6 = x0_q6 + (int32_t)tog_sym_round_rshift((int64_t)kx_q6 * y_q6, 6);
    y_q6 = y0_q6 + (int32_t)tog_sym_round_rshift((int64_t)ky_q6 * x_q6, 6);

    out.dx_q = i32_clamp((int32_t)tog_sym_round_rshift(x_q6, q_shift), -lim, lim);
    out.dy_q = i32_clamp((int32_t)tog_sym_round_rshift(y_q6, q_shift), -lim, lim);
    out.used_fallback_1d = false;
    return out;
}

static TogSubpelOut eval_parabolic_1d_proj(const int64_t z[9], int subpel_bit) {
    TogSubpelOut out = { 0, 0, false, 0, 0 };
    LinearSys2D sys;
    extract_linear_sys(z, &sys);
    const int32_t lim = ((int32_t)1) << (subpel_bit - 1);
    out.dx_q = (sys.d_x > 0) ? i32_clamp(tog_frac_div_sat1_round(sys.a1, sys.d_x, subpel_bit), -lim, lim) : 0;
    out.dy_q = (sys.d_y > 0) ? i32_clamp(tog_frac_div_sat1_round(sys.a2, sys.d_y, subpel_bit), -lim, lim) : 0;
    return out;
}

static int32_t optnavi_1d(int64_t l, int64_t c, int64_t r, int subpel_bit, int32_t lim) {
    if ((2 * c - l - r) <= 0) return 0;
    int64_t min_v = (l < r) ? l : r;
    int64_t y = i64_floor_rshift(r + l, 1) - min_v;
    int64_t y_plus = c - min_v;
    if (y_plus <= 0 || y == 0) return 0;
    int32_t res = tog_frac_div_sat1_round(y, y_plus, subpel_bit);
    if (l > r) res = -res;
    return i32_clamp(res, -lim, lim);
}

static TogSubpelOut eval_optnavi_3x3(const int64_t z[9], int subpel_bit) {
    TogSubpelOut out = { 0, 0, false, 0, 0 };
    int64_t vl = i64_floor_rshift(z[0] + 2 * z[3] + z[6], 2);
    int64_t vc = i64_floor_rshift(z[1] + 2 * z[4] + z[7], 2);
    int64_t vr = i64_floor_rshift(z[2] + 2 * z[5] + z[8], 2);

    int64_t ht = i64_floor_rshift(z[0] + 2 * z[1] + z[2], 2);
    int64_t hc = i64_floor_rshift(z[3] + 2 * z[4] + z[5], 2);
    int64_t hb = i64_floor_rshift(z[6] + 2 * z[7] + z[8], 2);

    const int32_t lim = ((int32_t)1) << (subpel_bit - 1);
    out.dx_q = optnavi_1d(vl, vc, vr, subpel_bit, lim);
    out.dy_q = optnavi_1d(ht, hc, hb, subpel_bit, lim);
    return out;
}

TogSubpelOut tog_subpel_eval_ex(
    const int64_t z[9], TogSubpixelMode mode, int subpel_bit,
    bool clamp_q6_63, int32_t den_damp_q12) {
    switch (mode) {
    case TOG_SUBPEL_OPTNAVI_3X3:               return eval_optnavi_3x3(z, subpel_bit);
    case TOG_SUBPEL_PARABOLIC_1D_PROJ:         return eval_parabolic_1d_proj(z, subpel_bit);
    case TOG_SUBPEL_PARABOLIC_2D_APPROX:       return eval_parabolic_2d_approx(z, subpel_bit);
    case TOG_SUBPEL_PARABOLIC_2D_DECOMP:       return eval_parabolic_2d_decomp(z, subpel_bit, clamp_q6_63, den_damp_q12);
    case TOG_SUBPEL_PARABOLIC_2D_DECOMP_MAX_Q6: return eval_parabolic_2d_decomp_max(z, 6, subpel_bit);
    case TOG_SUBPEL_PARABOLIC_2D_DECOMP_MAX_Q7: return eval_parabolic_2d_decomp_max(z, 7, subpel_bit);
    case TOG_SUBPEL_PARABOLIC_2D_DECOMP_MAX_Q8: return eval_parabolic_2d_decomp_max(z, 8, subpel_bit);
    case TOG_SUBPEL_PARABOLIC_2D_CLZ_S7:       return eval_parabolic_2d_clz_nbits(z, 6, subpel_bit);
    case TOG_SUBPEL_PARABOLIC_2D_CLZ_S8:       return eval_parabolic_2d_clz_nbits(z, 7, subpel_bit);
    case TOG_SUBPEL_PARABOLIC_2D_CLZ_S9:       return eval_parabolic_2d_clz_nbits(z, 8, subpel_bit);
    case TOG_SUBPEL_PARABOLIC_2D_CLZ_S10:      return eval_parabolic_2d_clz_nbits(z, 9, subpel_bit);
    case TOG_SUBPEL_PARABOLIC_2D_CLZ_S11:      return eval_parabolic_2d_clz_nbits(z, 10, subpel_bit);
    case TOG_SUBPEL_PARABOLIC_2D:
    default:                                   return eval_parabolic_2d_clz(z, subpel_bit);
    }
}

TogSubpelOut tog_subpel_eval(const int64_t z[9], TogSubpixelMode mode, int subpel_bit) {
    return tog_subpel_eval_ex(z, mode, subpel_bit, false, 0);
}
