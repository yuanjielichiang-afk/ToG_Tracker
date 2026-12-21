/*
 * ==============================================================================
 * 2602 C99 Bit-Exact Golden Vector Verifier
 * ==============================================================================
 * Reads subpel_golden_vectors.csv (existing 2,000 + high-anisotropy @Certain Angle
 * vectors) and verifies 100% bit-exact match against Python fixed_point_core.py for:
 *   - extract_parabolic_linear_sys (a1, a2, d_x, d_y, a5)
 *   - frac_div_sat1_round (x0_q6, y0_q6, kx_q6, ky_q6)
 *   - subpel_parabolic_2d_decomp_fixed (CLAMP_Q6_63=0 or 1, DEN_DAMP_Q12=0 or 128)
 *   - subpel_parabolic_2d_approx_fixed (CLAMP_Q6_63=0 or 1)
 *   - subpel_parabolic_2d_approx_s7_fixed
 *   - subpel_parabolic_2d_decomp_max_fixed (q_bits = 6 / 7 / 8)
 *   - subpel_parabolic_2d_clz_nbits_fixed (mag_bits = 6 / 7 / 8 / 9 / 10 / 12 -> S7..S13)
 *   - subpel_parabolic_2d_clz_fixed (ABI wrapper -> S13)
 *
 * Build examples:
 *   GCC/Clang: gcc -std=c99 -O2 -Wall -Wextra -DCLAMP_Q6_63=0 test_subpel_2602.c subpel_2602_ref.c -o test_subpel_2602
 *   MSVC     : cl /std:c11 /O2 /W4 /DCLAMP_Q6_63=0 test_subpel_2602.c subpel_2602_ref.c
 * ==============================================================================
 */

#define _CRT_SECURE_NO_WARNINGS
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "subpel_2602_ref.h"

int main(int argc, char **argv) {
    const char *csv_path = (argc > 1) ? argv[1] : "subpel_golden_vectors.csv";
    FILE *fp = fopen(csv_path, "r");
    if (!fp) {
        fprintf(stderr, "[ERROR] Cannot open %s\n", csv_path);
        return 1;
    }

    char line[2048];
    if (!fgets(line, sizeof(line), fp)) {
        fprintf(stderr, "[ERROR] Empty CSV file\n");
        fclose(fp);
        return 1;
    }

    int total = 0;
    int aniso_cnt = 0;
    int mismatches = 0;

    while (fgets(line, sizeof(line), fp)) {
        if (line[0] == '\0' || line[0] == '\n' || line[0] == '\r') {
            continue;
        }
        int id = 0;
        char ctype[64];
        long long z_ll[9];
        long long exp_a1, exp_a2, exp_dx, exp_dy, exp_a5;
        int exp_x0, exp_y0, exp_kx, exp_ky;
        int d_dx, d_dy, d_fb;
        int d63_dx, d63_dy, d63_fb;
        int d63d128_dx, d63d128_dy, d63d128_fb;
        int a_dx, a_dy, a_fb;
        int a63_dx, a63_dy, a63_fb;
        int as7_dx, as7_dy, as7_fb;
        int c_dx, c_dy, c_fb;
        int dm6_dx, dm6_dy, dm6_fb;
        int dm7_dx, dm7_dy, dm7_fb;
        int dm8_dx, dm8_dy, dm8_fb;
        int cs9_dx, cs9_dy, cs9_fb;
        int cs10_dx, cs10_dy, cs10_fb;
        int cs11_dx, cs11_dy, cs11_fb;
        int cs7_dx, cs7_dy, cs7_fb;
        int cs8_dx, cs8_dy, cs8_fb;

        int n = sscanf(
            line,
            "%d,%63[^,],"
            "%lld,%lld,%lld,%lld,%lld,%lld,%lld,%lld,%lld,"
            "%lld,%lld,%lld,%lld,%lld,"
            "%d,%d,%d,%d,"
            "%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,"
            "%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,"
            "%d,%d,%d,%d,%d,%d",
            &id, ctype,
            &z_ll[0], &z_ll[1], &z_ll[2],
            &z_ll[3], &z_ll[4], &z_ll[5],
            &z_ll[6], &z_ll[7], &z_ll[8],
            &exp_a1, &exp_a2, &exp_dx, &exp_dy, &exp_a5,
            &exp_x0, &exp_y0, &exp_kx, &exp_ky,
            &d_dx, &d_dy, &d_fb,
            &d63_dx, &d63_dy, &d63_fb,
            &d63d128_dx, &d63d128_dy, &d63d128_fb,
            &a_dx, &a_dy, &a_fb,
            &a63_dx, &a63_dy, &a63_fb,
            &as7_dx, &as7_dy, &as7_fb,
            &c_dx, &c_dy, &c_fb,
            &dm6_dx, &dm6_dy, &dm6_fb,
            &dm7_dx, &dm7_dy, &dm7_fb,
            &dm8_dx, &dm8_dy, &dm8_fb,
            &cs9_dx, &cs9_dy, &cs9_fb,
            &cs10_dx, &cs10_dy, &cs10_fb,
            &cs11_dx, &cs11_dy, &cs11_fb,
            &cs7_dx, &cs7_dy, &cs7_fb,
            &cs8_dx, &cs8_dy, &cs8_fb
        );
        if (n != 65) {
            fprintf(stderr, "[ERROR] Malformed row at line %d (parsed %d fields)\n", total + 2, n);
            fclose(fp);
            return 2;
        }

        int64_t z[9];
        for (int k = 0; k < 9; ++k) z[k] = (int64_t)z_ll[k];

        ParabolicLinearSys sys;
        extract_parabolic_linear_sys(z, &sys);
        int32_t x0 = (sys.d_x > 0) ? frac_div_sat1_round(sys.a1, sys.d_x, 6) : 0;
        int32_t y0 = (sys.d_y > 0) ? frac_div_sat1_round(sys.a2, sys.d_y, 6) : 0;
        int32_t kx = (sys.d_x > 0) ? frac_div_sat1_round(sys.a5, sys.d_x, 6) : 0;
        int32_t ky = (sys.d_y > 0) ? frac_div_sat1_round(sys.a5, sys.d_y, 6) : 0;

        SubpelResult rd   = subpel_parabolic_2d_decomp_fixed(z, 5);
        SubpelResult ra   = subpel_parabolic_2d_approx_fixed(z, 5);
        SubpelResult ras  = subpel_parabolic_2d_approx_s7_fixed(z, 5);
        SubpelResult rc   = subpel_parabolic_2d_clz_fixed(z, 5);
        SubpelResult rdm6 = subpel_parabolic_2d_decomp_max_fixed(z, 6, 5);
        SubpelResult rdm7 = subpel_parabolic_2d_decomp_max_fixed(z, 7, 5);
        SubpelResult rdm8 = subpel_parabolic_2d_decomp_max_fixed(z, 8, 5);
        SubpelResult rcs7  = subpel_parabolic_2d_clz_nbits_fixed(z, 6, 5);
        SubpelResult rcs8  = subpel_parabolic_2d_clz_nbits_fixed(z, 7, 5);
        SubpelResult rcs9  = subpel_parabolic_2d_clz_nbits_fixed(z, 8, 5);
        SubpelResult rcs10 = subpel_parabolic_2d_clz_nbits_fixed(z, 9, 5);
        SubpelResult rcs11 = subpel_parabolic_2d_clz_nbits_fixed(z, 10, 5);

#if CLAMP_Q6_63
#if (DEN_DAMP_Q12 == 128)
        int ed_dx = d63d128_dx, ed_dy = d63d128_dy, ed_fb = d63d128_fb;
#else
        int ed_dx = d63_dx, ed_dy = d63_dy, ed_fb = d63_fb;
#endif
        int ea_dx = a63_dx, ea_dy = a63_dy, ea_fb = a63_fb;
#else
        int ed_dx = d_dx, ed_dy = d_dy, ed_fb = d_fb;
        int ea_dx = a_dx, ea_dy = a_dy, ea_fb = a_fb;
#endif

        bool ok =
            (sys.a1 == (int64_t)exp_a1 && sys.a2 == (int64_t)exp_a2 &&
             sys.d_x == (int64_t)exp_dx && sys.d_y == (int64_t)exp_dy &&
             sys.a5 == (int64_t)exp_a5) &&
            (x0 == exp_x0 && y0 == exp_y0 && kx == exp_kx && ky == exp_ky) &&
            (rd.dx_q == ed_dx && rd.dy_q == ed_dy && (int)rd.used_fallback_1d == ed_fb) &&
            (ra.dx_q == ea_dx && ra.dy_q == ea_dy && (int)ra.used_fallback_1d == ea_fb) &&
            (ras.dx_q == as7_dx && ras.dy_q == as7_dy && (int)ras.used_fallback_1d == as7_fb) &&
            (rc.dx_q == c_dx && rc.dy_q == c_dy && (int)rc.used_fallback_1d == c_fb) &&
            (rdm6.dx_q == dm6_dx && rdm6.dy_q == dm6_dy && (int)rdm6.used_fallback_1d == dm6_fb) &&
            (rdm7.dx_q == dm7_dx && rdm7.dy_q == dm7_dy && (int)rdm7.used_fallback_1d == dm7_fb) &&
            (rdm8.dx_q == dm8_dx && rdm8.dy_q == dm8_dy && (int)rdm8.used_fallback_1d == dm8_fb) &&
            (rcs9.dx_q == cs9_dx && rcs9.dy_q == cs9_dy && (int)rcs9.used_fallback_1d == cs9_fb) &&
            (rcs10.dx_q == cs10_dx && rcs10.dy_q == cs10_dy && (int)rcs10.used_fallback_1d == cs10_fb) &&
            (rcs11.dx_q == cs11_dx && rcs11.dy_q == cs11_dy && (int)rcs11.used_fallback_1d == cs11_fb) &&
            (rcs7.dx_q == cs7_dx && rcs7.dy_q == cs7_dy && (int)rcs7.used_fallback_1d == cs7_fb) &&
            (rcs8.dx_q == cs8_dx && rcs8.dy_q == cs8_dy && (int)rcs8.used_fallback_1d == cs8_fb);

        if (strstr(ctype, "aniso") != NULL) {
            aniso_cnt++;
        }

        if (!ok) {
            if (mismatches < 10) {
                fprintf(stderr,
                    "[MISMATCH] id=%d (%s) | decomp=(%d,%d,%d) vs (%d,%d,%d) | dmax8=(%d,%d,%d) vs (%d,%d,%d) | clz9=(%d,%d,%d) vs (%d,%d,%d)\n",
                    id, ctype,
                    rd.dx_q, rd.dy_q, (int)rd.used_fallback_1d, ed_dx, ed_dy, ed_fb,
                    rdm8.dx_q, rdm8.dy_q, (int)rdm8.used_fallback_1d, dm8_dx, dm8_dy, dm8_fb,
                    rcs9.dx_q, rcs9.dy_q, (int)rcs9.used_fallback_1d, cs9_dx, cs9_dy, cs9_fb
                );
            }
            mismatches++;
        }
        total++;
    }

    fclose(fp);
    printf("[C99 VERIFY | CLAMP_Q6_63=%d DEN_DAMP_Q12=%d SHIFT_ADD=%d] Checked %d vectors (aniso=%d) -> Mismatches = %d (%s)\n",
           CLAMP_Q6_63, DEN_DAMP_Q12, SUBPEL_CLZ_USE_SHIFT_ADD, total, aniso_cnt, mismatches,
           (mismatches == 0) ? "100% BIT-EXACT PASS" : "FAIL");
    return (mismatches == 0) ? 0 : 1;
}
