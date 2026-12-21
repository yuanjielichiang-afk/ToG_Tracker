/*
 * ==============================================================================
 * 2602 Subpixel 2D Parabolic Fixed-Point Reference Implementation (Standard C99)
 * ==============================================================================
 * Zero external dependencies (stdint.h, stdbool.h only).
 * 100% Bit-Exact Reference matching ToG_Tracker/fixed_point_core.py.
 *
 * 1. Coordinate & Indexing Convention (row / column):
 *    The 3x3 correlation patch z[row][column] is indexed as:
 *      row    (y-axis, dy in {-1, 0, +1}): row 0 = top    (dy = -1)
 *                                          row 1 = center (dy =  0)
 *                                          row 2 = bottom (dy = +1)
 *      column (x-axis, dx in {-1, 0, +1}): col 0 = left   (dx = -1)
 *                                          col 1 = center (dx =  0)
 *                                          col 2 = right  (dx = +1)
 *    Flattened 9-element layout: z[row * 3 + col] -> {z00,z01,z02, z10,z11,z12, z20,z21,z22}.
 *
 * 2. CRITICAL SIGN CONVENTION CHECK FOR a5 (Cross-Coupling Term):
 *    Surface model: f(x, y) = a0 + a1*x + a2*y + a3*x^2 + a4*y^2 + a5*x*y
 *    where x = col - 1 in {-1, 0, +1}, y = row - 1 in {-1, 0, +1}.
 *    Least-squares diagonal term (scaled by 12):
 *      a5 = 3 * (z[2][2] - z[2][0] - z[0][2] + z[0][0])
 *    Linear stationary-point system (with d_x = -2*a3_fixed > 0, d_y = -2*a4_fixed > 0):
 *      d_x * x - a5 * y = a1
 *     -a5  * x + d_y * y = a2
 *    NOTE: If your C-model defines y-axis inverted (up = +1), the sign of a2 and a5
 *          flips together. Always verify with subpel_golden_vectors.csv!
 *
 * 3. Bit-Width Notation (Relative to patch_int width P):
 *    - S<W> (1s+Ii+Ff): signed W-bit fixed-point (1 sign, I integer, F fractional)
 *    - U<W> (0s+Ii+Ff): unsigned W-bit fixed-point
 *    - Example P values:
 *        2602 (N=4, box2_saddle3, no-CSBC): P = S15 (1s+6i+8f, Q.8)
 *        ToG  (N=8, bandpass3x7,  CSBC 4x): P = S26 (1s+17i+8f, Q.8)
 *    - Coefficient worst-case widths:
 *        a1, a2, a5 : S(P + 4)  (2602: S19; ToG: S30)
 *        d_x, d_y   : S(P + 6)  (2602: S21; ToG: S32)
 *    - Output widths:
 *        dx_q, dy_q : S6 (1s+0i+5f, Q.5 = 1/32 px, SAT [-16, +16] = +-0.5 px)
 *
 * 4. Compile-Time Option:
 *    - CLAMP_Q6_63 = 0 (default): x0/y0/kx/ky in [-64, +64] -> S8 (1s+1i+6f), 8x8 mul
 *    - CLAMP_Q6_63 = 1          : x0/y0/kx/ky SAT [-63, +63] -> S7 (1s+0i+6f), 7x7 mul
 *                                 (or 6-cycle shift-add 0-mul; decomp den_q12 >= 127 > 0)
 * ==============================================================================
 */

#ifndef SUBPEL_2602_REF_H
#define SUBPEL_2602_REF_H

#include <stdint.h>
#include <stdbool.h>

#ifndef CLAMP_Q6_63
#define CLAMP_Q6_63 0
#endif

#ifndef DEN_DAMP_Q12
#define DEN_DAMP_Q12 0
#endif

#ifndef SUBPEL_CLZ_USE_SHIFT_ADD
#define SUBPEL_CLZ_USE_SHIFT_ADD 0
#endif

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    int64_t a1;   /* S(P+4) (1s+(P-5)i+8f) | exact 0-mul */
    int64_t a2;   /* S(P+4) (1s+(P-5)i+8f) | exact 0-mul */
    int64_t d_x;  /* S(P+6) (1s+(P-3)i+8f) | exact 0-mul (-2*a3_fixed) */
    int64_t d_y;  /* S(P+6) (1s+(P-3)i+8f) | exact 0-mul (-2*a4_fixed) */
    int64_t a5;   /* S(P+4) (1s+(P-5)i+8f) | exact 0-mul (cross-coupling) */
} ParabolicLinearSys;

typedef struct {
    int32_t dx_q;            /* S6 (1s+0i+5f) | SAT [-16, +16] for subpel_bit=5 */
    int32_t dy_q;            /* S6 (1s+0i+5f) | SAT [-16, +16] for subpel_bit=5 */
    bool    used_fallback_1d;/* true if concave/saddle/coupling guard triggered 1D fallback */
} SubpelResult;

/* Symmetric round-half-up arithmetic right shift (no negative bias). */
int64_t sym_round_rshift(int64_t val, int sh);

/*
 * Fractional-only 2-bit/cycle shift-subtractor (0 general HW divider):
 *   - Valid for |numer| < |denom|; saturates to +-(1 << frac_bits) if |numer| >= |denom|.
 *   - Guard bit + symmetric round-half-up to Q.frac_bits.
 *   - Internal remainder width: U(W_denom + frac_bits + extra), extra in {1, 2}.
 */
int32_t frac_div_sat1_round(int64_t numer, int64_t denom, int frac_bits);

/* Extract linear system (d_x*x - a5*y = a1, -a5*x + d_y*y = a2) from 3x3 patch z[row*3 + col]. */
void extract_parabolic_linear_sys(const int64_t z[9], ParabolicLinearSys *out);

/*
 * Tier 3 (Recommended for 2602): Exact Divide-Then-Multiply 2D Decomposition.
 *   - Controlled by CLAMP_Q6_63 (0: S8 8x8 mul; 1: S7 7x7 mul / 6-cycle 0-mul).
 *   - Intermediate nx_q12, ny_q12: S15 (chk S16); den_q12: U13 (chk S16).
 */
SubpelResult subpel_parabolic_2d_decomp_fixed(const int64_t z[9], int subpel_bit);

/*
 * Tier 2: 2-Step Gauss-Seidel Iterative 2D Approximation.
 *   - Controlled by CLAMP_Q6_63 (0: S8 x0/y0/kx/ky; 1: S7 SAT [-63, +63]).
 *   - 2-step intermediate x_q6, y_q6: S10 (1s+3i+6f).
 */
SubpelResult subpel_parabolic_2d_approx_fixed(const int64_t z[9], int subpel_bit);

/*
 * Tier 2 (S7 Hardware-Hardened): 2-Step Gauss-Seidel with Per-Step S7 [-63, +63] Clamp.
 *   - All inputs and per-step x_q6/y_q6 clamped to S7 (1s+0i+6f).
 *   - Strictly 7x7 -> S13 multiplier (max 3969) and S8 adder (max 125).
 */
SubpelResult subpel_parabolic_2d_approx_s7_fixed(const int64_t z[9], int subpel_bit);

/*
 * Tier 3b (Anisotropic-Safe): Exact Divide-Then-Multiply 2D Decomposition with M = max(d_x, d_y).
 *   - Eliminates false 1D fallbacks at strong anisotropic angles where min(d_x,d_y) <= |a5| < sqrt(d_x*d_y).
 *   - Supports q_bits in {6, 7, 8}:
 *       Q.6: r_q U7, k/u0/v0 S8 (8x8 mul),   nu/nv S15, den U13 (S14)
 *       Q.7: r_q U8, k/u0/v0 S9 (9x9 mul),   nu/nv S17, den U15 (S16)
 *       Q.8: r_q U9, k/u0/v0 S10 (10x10 mul), nu/nv S19, den U17 (S18)
 */
SubpelResult subpel_parabolic_2d_decomp_max_fixed(const int64_t z[9], int q_bits, int subpel_bit);

/*
 * Full 2D Parameterized CLZ: Dynamic Shift to S(mag_bits+1) + Cramer's Rule.
 *   - Supports mag_bits in {6, 7, 8, 9, 10, 12}:
 *       mag_bits=6  -> CLZ S7  ([-63,  +63],  6-cyc shift-add 0-mul / 7x7, det S16, num S15)
 *       mag_bits=7  -> CLZ S8  ([-127, +127], 8x8 mul / 7-cyc shift-add,     det S18, num S17)
 *       mag_bits=8  -> CLZ S9  ([-255, +255],   9x9 mul,   det S20, num S19)
 *       mag_bits=9  -> CLZ S10 ([-511, +511],  10x10 mul,  det S22, num S21)
 *       mag_bits=10 -> CLZ S11 ([-1023,+1023], 11x11 mul,  det S24, num S23)
 *       mag_bits=12 -> CLZ S13 ([-4095,+4095], 13x13 mul,  det S28, num S27)
 */
SubpelResult subpel_parabolic_2d_clz_nbits_fixed(const int64_t z[9], int mag_bits, int subpel_bit);

/*
 * Full 2D Golden Reference (ABI-compatible wrapper): CLZ Dynamic Shift to S13 (mag_bits=12).
 *   - Normalized a1..a5: S13 (1s+12i+0f) [-4095, +4095].
 *   - det, num_x, num_y: S28 (1s+27i+0f).
 */
SubpelResult subpel_parabolic_2d_clz_fixed(const int64_t z[9], int subpel_bit);

#ifdef __cplusplus
}
#endif

#endif /* SUBPEL_2602_REF_H */
