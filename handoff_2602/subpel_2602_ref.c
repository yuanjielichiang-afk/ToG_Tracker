/*
 * ==============================================================================
 * 2602 Subpixel 2D Parabolic Fixed-Point Reference Implementation (Standard C99)
 * ==============================================================================
 * Bit-Exact C99 port of ToG_Tracker/fixed_point_core.py.
 */

#include "subpel_2602_ref.h"

static inline int64_t i64_abs(int64_t v) {
    return (v < 0) ? -v : v;
}

static inline int32_t i32_clamp(int32_t v, int32_t lo, int32_t hi) {
    return (v < lo) ? lo : ((v > hi) ? hi : v);
}

static inline int64_t i64_clamp(int64_t v, int64_t lo, int64_t hi) {
    return (v < lo) ? lo : ((v > hi) ? hi : v);
}

static int u64_bit_length(uint64_t v) {
    int bits = 0;
    while (v > 0U) {
        v >>= 1U;
        bits++;
    }
    return bits;
}

int64_t sym_round_rshift(int64_t val, int sh) {
    if (sh <= 0) {
        return val;
    }
    int64_t half = ((int64_t)1) << (sh - 1);
    if (val >= 0) {
        return (val + half) >> sh;
    }
    return -((-val + half) >> sh);
}

int32_t frac_div_sat1_round(int64_t numer, int64_t denom, int frac_bits) {
    if (numer == 0 || denom == 0) {
        return 0;
    }
    int32_t sign = ((numer > 0) ^ (denom > 0)) ? -1 : 1;
    uint64_t n = (uint64_t)i64_abs(numer);
    uint64_t d = (uint64_t)i64_abs(denom);
    if (n >= d) {
        return sign * (((int32_t)1) << frac_bits);
    }

    int extra = ((frac_bits & 1) == 0) ? 2 : 1;
    int fb = frac_bits + extra;
    uint32_t res = 0U;
    uint64_t rem = n << fb;  /* U(W_denom + fb) */
    for (int i = fb - 1; i >= 0; i -= 2) {
        uint64_t di = d << i;
        uint64_t dj = d << (i - 1);
        if (rem >= di) {
            rem -= di;
            res += (1U << i);
        }
        if (rem >= dj) {
            rem -= dj;
            res += (1U << (i - 1));
        }
    }

    uint32_t q = (extra == 1) ? ((res + 1U) >> 1U) : ((res + 2U) >> 2U);
    return sign * (int32_t)q;
}

void extract_parabolic_linear_sys(const int64_t z[9], ParabolicLinearSys *out) {
    /*
     * z[row*3 + col]:
     *   row 0: z[0], z[1], z[2]
     *   row 1: z[3], z[4], z[5]
     *   row 2: z[6], z[7], z[8]
     */
    int64_t a1 = ((z[2] - z[0]) + (z[5] - z[3]) + (z[8] - z[6])) << 1;  /* S(P+4) | exact 0-mul */
    int64_t a2 = ((z[6] - z[0]) + (z[7] - z[1]) + (z[8] - z[2])) << 1;  /* S(P+4) | exact 0-mul */

    int64_t dx_sum =
        (2 * z[1] - z[2] - z[0]) +
        (2 * z[4] - z[5] - z[3]) +
        (2 * z[7] - z[8] - z[6]);
    int64_t dy_sum =
        (2 * z[3] - z[6] - z[0]) +
        (2 * z[4] - z[7] - z[1]) +
        (2 * z[5] - z[8] - z[2]);

    int64_t d_x = dx_sum << 2;                                           /* S(P+6) | exact 0-mul */
    int64_t d_y = dy_sum << 2;                                           /* S(P+6) | exact 0-mul */
    int64_t d_diag = z[8] - z[6] - z[2] + z[0];
    int64_t a5 = (d_diag << 1) + d_diag;                                 /* S(P+4) | exact 0-mul */

    out->a1 = a1;
    out->a2 = a2;
    out->d_x = d_x;
    out->d_y = d_y;
    out->a5 = a5;
}

SubpelResult subpel_parabolic_2d_decomp_fixed(const int64_t z[9], int subpel_bit) {
    ParabolicLinearSys sys;
    extract_parabolic_linear_sys(z, &sys);

    int32_t lim = ((int32_t)1) << (subpel_bit - 1);
    int q_shift = (6 > subpel_bit) ? (6 - subpel_bit) : 0;

    int32_t x0_q6 = (sys.d_x > 0) ? frac_div_sat1_round(sys.a1, sys.d_x, 6) : 0;  /* S8 [-64,+64] */
    int32_t y0_q6 = (sys.d_y > 0) ? frac_div_sat1_round(sys.a2, sys.d_y, 6) : 0;  /* S8 [-64,+64] */
#if CLAMP_Q6_63
    x0_q6 = i32_clamp(x0_q6, -63, 63);  /* S7 (1s+0i+6f) | SAT [-63,+63] */
    y0_q6 = i32_clamp(y0_q6, -63, 63);  /* S7 (1s+0i+6f) | SAT [-63,+63] */
#endif

    SubpelResult res;
    if (sys.d_x <= 0 || sys.d_y <= 0 || i64_abs(sys.a5) >= sys.d_x || i64_abs(sys.a5) >= sys.d_y) {
        res.dx_q = i32_clamp((int32_t)sym_round_rshift(x0_q6, q_shift), -lim, lim);  /* S6 | SAT */
        res.dy_q = i32_clamp((int32_t)sym_round_rshift(y0_q6, q_shift), -lim, lim);  /* S6 | SAT */
        res.used_fallback_1d = true;
        return res;
    }

    int32_t kx_q6 = frac_div_sat1_round(sys.a5, sys.d_x, 6);  /* S8 [-64,+64] */
    int32_t ky_q6 = frac_div_sat1_round(sys.a5, sys.d_y, 6);  /* S8 [-64,+64] */
#if CLAMP_Q6_63
    kx_q6 = i32_clamp(kx_q6, -63, 63);  /* S7 (1s+0i+6f) | SAT [-63,+63] */
    ky_q6 = i32_clamp(ky_q6, -63, 63);  /* S7 (1s+0i+6f) | SAT [-63,+63] */
#endif

    int32_t nx_q12  = (x0_q6 << 6) + kx_q6 * y0_q6;                /* S15 (1s+2i+12f) | 8x8 (or 7x7) mul, chk S16 */
    int32_t ny_q12  = (y0_q6 << 6) + ky_q6 * x0_q6;                /* S15 (1s+2i+12f) | 8x8 (or 7x7) mul, chk S16 */
    int32_t den_q12 = (1 << 12) - kx_q6 * ky_q6 + (DEN_DAMP_Q12);  /* U13/S15         | >=127 if CLAMP_Q6_63=1 */

    if (den_q12 <= 0) {
        res.dx_q = i32_clamp((int32_t)sym_round_rshift(x0_q6, q_shift), -lim, lim);
        res.dy_q = i32_clamp((int32_t)sym_round_rshift(y0_q6, q_shift), -lim, lim);
        res.used_fallback_1d = true;
        return res;
    }

    res.dx_q = i32_clamp(frac_div_sat1_round(nx_q12, den_q12, subpel_bit), -lim, lim);  /* S6 (1s+0i+5f) */
    res.dy_q = i32_clamp(frac_div_sat1_round(ny_q12, den_q12, subpel_bit), -lim, lim);  /* S6 (1s+0i+5f) */
    res.used_fallback_1d = false;
    return res;
}

SubpelResult subpel_parabolic_2d_approx_fixed(const int64_t z[9], int subpel_bit) {
    ParabolicLinearSys sys;
    extract_parabolic_linear_sys(z, &sys);

    int32_t lim = ((int32_t)1) << (subpel_bit - 1);
    int q_shift = (6 > subpel_bit) ? (6 - subpel_bit) : 0;

    int32_t x0_q6 = (sys.d_x > 0) ? frac_div_sat1_round(sys.a1, sys.d_x, 6) : 0;  /* S8 [-64,+64] */
    int32_t y0_q6 = (sys.d_y > 0) ? frac_div_sat1_round(sys.a2, sys.d_y, 6) : 0;  /* S8 [-64,+64] */
#if CLAMP_Q6_63
    x0_q6 = i32_clamp(x0_q6, -63, 63);  /* S7 (1s+0i+6f) | SAT [-63,+63] */
    y0_q6 = i32_clamp(y0_q6, -63, 63);  /* S7 (1s+0i+6f) | SAT [-63,+63] */
#endif

    SubpelResult res;
    if (sys.d_x <= 0 || sys.d_y <= 0 || i64_abs(sys.a5) >= sys.d_x || i64_abs(sys.a5) >= sys.d_y) {
        res.dx_q = i32_clamp((int32_t)sym_round_rshift(x0_q6, q_shift), -lim, lim);
        res.dy_q = i32_clamp((int32_t)sym_round_rshift(y0_q6, q_shift), -lim, lim);
        res.used_fallback_1d = true;
        return res;
    }

    int32_t kx_q6 = frac_div_sat1_round(sys.a5, sys.d_x, 6);  /* S8 [-64,+64] */
    int32_t ky_q6 = frac_div_sat1_round(sys.a5, sys.d_y, 6);  /* S8 [-64,+64] */
#if CLAMP_Q6_63
    kx_q6 = i32_clamp(kx_q6, -63, 63);  /* S7 (1s+0i+6f) | SAT [-63,+63] */
    ky_q6 = i32_clamp(ky_q6, -63, 63);  /* S7 (1s+0i+6f) | SAT [-63,+63] */
#endif

    /* 2-step Gauss-Seidel iteration (intermediate x_q6/y_q6: S10 1s+3i+6f) */
    int32_t x_q6 = x0_q6 + (int32_t)sym_round_rshift((int64_t)kx_q6 * y0_q6, 6);
    int32_t y_q6 = y0_q6 + (int32_t)sym_round_rshift((int64_t)ky_q6 * x_q6,  6);
    x_q6 = x0_q6 + (int32_t)sym_round_rshift((int64_t)kx_q6 * y_q6, 6);
    y_q6 = y0_q6 + (int32_t)sym_round_rshift((int64_t)ky_q6 * x_q6, 6);

    res.dx_q = i32_clamp((int32_t)sym_round_rshift(x_q6, q_shift), -lim, lim);  /* S6 (1s+0i+5f) */
    res.dy_q = i32_clamp((int32_t)sym_round_rshift(y_q6, q_shift), -lim, lim);  /* S6 (1s+0i+5f) */
    res.used_fallback_1d = false;
    return res;
}

SubpelResult subpel_parabolic_2d_approx_s7_fixed(const int64_t z[9], int subpel_bit) {
    ParabolicLinearSys sys;
    extract_parabolic_linear_sys(z, &sys);

    int32_t lim = ((int32_t)1) << (subpel_bit - 1);
    int q_shift = (6 > subpel_bit) ? (6 - subpel_bit) : 0;

    int32_t x0_q6 = (sys.d_x > 0) ? i32_clamp(frac_div_sat1_round(sys.a1, sys.d_x, 6), -63, 63) : 0; /* S7 */
    int32_t y0_q6 = (sys.d_y > 0) ? i32_clamp(frac_div_sat1_round(sys.a2, sys.d_y, 6), -63, 63) : 0; /* S7 */

    SubpelResult res;
    if (sys.d_x <= 0 || sys.d_y <= 0 || i64_abs(sys.a5) >= sys.d_x || i64_abs(sys.a5) >= sys.d_y) {
        res.dx_q = i32_clamp((int32_t)sym_round_rshift(x0_q6, q_shift), -lim, lim);
        res.dy_q = i32_clamp((int32_t)sym_round_rshift(y0_q6, q_shift), -lim, lim);
        res.used_fallback_1d = true;
        return res;
    }

    int32_t kx_q6 = i32_clamp(frac_div_sat1_round(sys.a5, sys.d_x, 6), -63, 63); /* S7 */
    int32_t ky_q6 = i32_clamp(frac_div_sat1_round(sys.a5, sys.d_y, 6), -63, 63); /* S7 */

    /* All 4 steps strictly 7x7 -> S13 mul (max 3969), S8 add (max 125), S7 clamp [-63,+63] */
    int32_t x_q6 = i32_clamp(x0_q6 + (int32_t)sym_round_rshift((int64_t)kx_q6 * y0_q6, 6), -63, 63);
    int32_t y_q6 = i32_clamp(y0_q6 + (int32_t)sym_round_rshift((int64_t)ky_q6 * x_q6,  6), -63, 63);
    x_q6         = i32_clamp(x0_q6 + (int32_t)sym_round_rshift((int64_t)kx_q6 * y_q6,  6), -63, 63);
    y_q6         = i32_clamp(y0_q6 + (int32_t)sym_round_rshift((int64_t)ky_q6 * x_q6,  6), -63, 63);

    res.dx_q = i32_clamp((int32_t)sym_round_rshift(x_q6, q_shift), -lim, lim);   /* S6 (1s+0i+5f) */
    res.dy_q = i32_clamp((int32_t)sym_round_rshift(y_q6, q_shift), -lim, lim);   /* S6 (1s+0i+5f) */
    res.used_fallback_1d = false;
    return res;
}

static int32_t parabolic_1d_fallback(int64_t s1, int64_t s2, int64_t s3, int subpel_bit, int32_t lim) {
    int64_t den = 2 * (2 * s2 - s1 - s3);
    if (den <= 0) {
        return 0;
    }
    int64_t num = s3 - s1;
    int32_t v = frac_div_sat1_round(num, den, subpel_bit);
    return i32_clamp(v, -lim, lim);
}

SubpelResult subpel_parabolic_2d_decomp_max_fixed(const int64_t z[9], int q_bits, int subpel_bit) {
    ParabolicLinearSys sys;
    extract_parabolic_linear_sys(z, &sys);

    int32_t lim = ((int32_t)1) << (subpel_bit - 1);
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

    SubpelResult res;
    if (sys.d_x <= 0 || sys.d_y <= 0 || i64_abs(sys.a5) >= M) {
        res.dx_q = (sys.d_x > 0) ? i32_clamp(frac_div_sat1_round(sys.a1, sys.d_x, subpel_bit), -lim, lim) : 0;
        res.dy_q = (sys.d_y > 0) ? i32_clamp(frac_div_sat1_round(sys.a2, sys.d_y, subpel_bit), -lim, lim) : 0;
        res.used_fallback_1d = true;
        return res;
    }

    /* 4 fractional ratios in Q.q_bits: r_q U(q+1), k_q/u0_q/v0_q S(q+2) */
    int32_t r_q  = frac_div_sat1_round(m_small, M, q_bits);
    int32_t k_q  = frac_div_sat1_round(sys.a5,  M, q_bits);
    int32_t u0_q = frac_div_sat1_round(b_big,   M, q_bits);
    int32_t v0_q = frac_div_sat1_round(b_small, M, q_bits);

    /* Q.6: den U13(S14), nu/nv S15 | Q.7: den U15(S16), nu/nv S17 | Q.8: den U17(S18), nu/nv S19 */
    int64_t den_q2 = ((int64_t)r_q << q_bits) - (int64_t)k_q * (int64_t)k_q;
    if (den_q2 <= 0) {
        res.dx_q = i32_clamp(frac_div_sat1_round(sys.a1, sys.d_x, subpel_bit), -lim, lim);
        res.dy_q = i32_clamp(frac_div_sat1_round(sys.a2, sys.d_y, subpel_bit), -lim, lim);
        res.used_fallback_1d = true;
        return res;
    }

    int64_t nu_q2 = (int64_t)r_q * (int64_t)u0_q + (int64_t)k_q * (int64_t)v0_q;
    int64_t nv_q2 = ((int64_t)v0_q << q_bits)    + (int64_t)k_q * (int64_t)u0_q;

    int32_t u_q = i32_clamp(frac_div_sat1_round(nu_q2, den_q2, subpel_bit), -lim, lim);  /* S6 (1s+0i+5f) */
    int32_t v_q = i32_clamp(frac_div_sat1_round(nv_q2, den_q2, subpel_bit), -lim, lim);  /* S6 (1s+0i+5f) */
    res.dx_q = swapped ? v_q : u_q;
    res.dy_q = swapped ? u_q : v_q;
    res.used_fallback_1d = false;
    return res;
}

static inline int64_t clz_mul_s(int64_t a, int64_t b, int mag_bits) {
#if SUBPEL_CLZ_USE_SHIFT_ADD
    if (a == 0 || b == 0) return 0;
    bool neg = (b < 0);
    uint64_t ub = (uint64_t)(neg ? -b : b);
    int64_t acc = 0;
    for (int bit = 0; bit < mag_bits; ++bit) {
        if ((ub >> (unsigned)bit) & 1U) {
            acc += (a << bit);
        }
    }
    return neg ? -acc : acc;
#else
    (void)mag_bits;
    return a * b;
#endif
}

SubpelResult subpel_parabolic_2d_clz_nbits_fixed(const int64_t z[9], int mag_bits, int subpel_bit) {
    int64_t a1 = 2 * ((z[2] - z[0]) + (z[5] - z[3]) + (z[8] - z[6]));  /* S(P+4) */
    int64_t a2 = 2 * ((z[6] - z[0]) + (z[7] - z[1]) + (z[8] - z[2]));  /* S(P+4) */
    int64_t a3 = 2 * (
        (z[2] + z[0] - 2 * z[1]) +
        (z[5] + z[3] - 2 * z[4]) +
        (z[8] + z[6] - z[7] * 2)
    );  /* S(P+5) */
    int64_t a4 = 2 * (
        (z[6] + z[0] - 2 * z[3]) +
        (z[7] + z[1] - 2 * z[4]) +
        (z[8] + z[2] - 2 * z[5])
    );  /* S(P+5) */
    int64_t a5 = 3 * (z[8] - z[6] - z[2] + z[0]);                      /* S(P+4) */

    int64_t m = i64_abs(a1);
    if (i64_abs(a2) > m) m = i64_abs(a2);
    if (i64_abs(a3) > m) m = i64_abs(a3);
    if (i64_abs(a4) > m) m = i64_abs(a4);
    if (i64_abs(a5) > m) m = i64_abs(a5);

    int64_t max_mag = (((int64_t)1) << mag_bits) - 1;
    int bl = u64_bit_length((uint64_t)m);
    int sh = (bl > mag_bits) ? (bl - mag_bits) : 0;
    if (sh > 0) {
        a1 = i64_clamp(sym_round_rshift(a1, sh), -max_mag, max_mag);  /* S(mag_bits+1) */
        a2 = i64_clamp(sym_round_rshift(a2, sh), -max_mag, max_mag);  /* S(mag_bits+1) */
        a3 = i64_clamp(sym_round_rshift(a3, sh), -max_mag, max_mag);  /* S(mag_bits+1) */
        a4 = i64_clamp(sym_round_rshift(a4, sh), -max_mag, max_mag);  /* S(mag_bits+1) */
        a5 = i64_clamp(sym_round_rshift(a5, sh), -max_mag, max_mag);  /* S(mag_bits+1) */
    }

    int64_t det = 4 * clz_mul_s(a3, a4, mag_bits) - clz_mul_s(a5, a5, mag_bits);  /* S(2*mag_bits+4) */
    int32_t lim = ((int32_t)1) << (subpel_bit - 1);

    SubpelResult res;
    if (det <= 0 || a3 >= 0 || a4 >= 0) {
        res.dx_q = parabolic_1d_fallback(z[3], z[4], z[5], subpel_bit, lim);
        res.dy_q = parabolic_1d_fallback(z[1], z[4], z[7], subpel_bit, lim);
        res.used_fallback_1d = true;
        return res;
    }

    int64_t num_x = -2 * clz_mul_s(a4, a1, mag_bits) + clz_mul_s(a5, a2, mag_bits);  /* S(2*mag_bits+3) */
    int64_t num_y = -2 * clz_mul_s(a3, a2, mag_bits) + clz_mul_s(a5, a1, mag_bits);  /* S(2*mag_bits+3) */
    res.dx_q = i32_clamp(frac_div_sat1_round(num_x, det, subpel_bit), -lim, lim);  /* S6 (1s+0i+5f) */
    res.dy_q = i32_clamp(frac_div_sat1_round(num_y, det, subpel_bit), -lim, lim);  /* S6 (1s+0i+5f) */
    res.used_fallback_1d = false;
    return res;
}

SubpelResult subpel_parabolic_2d_clz_fixed(const int64_t z[9], int subpel_bit) {
    return subpel_parabolic_2d_clz_nbits_fixed(z, 12, subpel_bit);
}
