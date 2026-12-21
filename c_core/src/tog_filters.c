/*
 * ==============================================================================
 * ToG Tracker C99 Core - Fixed-Point Math Primitives & 0-Multiplier Filters
 * ==============================================================================
 * Bit-exact port of fixed_point_core.py Stage 1 filters and reciprocal ROM.
 */

#include "tog_tracker.h"

static inline int32_t i32_abs(int32_t v) { return (v < 0) ? -v : v; }
static inline int64_t i64_abs(int64_t v) { return (v < 0) ? -v : v; }
static inline int32_t i32_clamp(int32_t v, int32_t lo, int32_t hi) {
    return (v < lo) ? lo : ((v > hi) ? hi : v);
}

/* Rounded Q.16 1D reciprocal ROM for i = 0..64: ((1<<16) + (i>>1)) / i */
static const int32_t TOG_INV_Q16_LUT[65] = {
    0,
    65536, 32768, 21845, 16384, 13107, 10923,  9362,  8192,
     7282,  6554,  5958,  5461,  5041,  4681,  4369,  4096,
     3855,  3641,  3449,  3277,  3121,  2979,  2849,  2731,
     2621,  2521,  2427,  2341,  2260,  2185,  2114,  2048,
     1986,  1928,  1872,  1820,  1771,  1725,  1680,  1638,
     1598,  1560,  1524,  1489,  1456,  1425,  1394,  1365,
     1337,  1311,  1285,  1260,  1237,  1214,  1192,  1170,
     1150,  1130,  1111,  1092,  1074,  1057,  1040,  1024
};

int32_t tog_inv_q16(int32_t n) {
    if (n <= 0 || n > 64) return 0;
    return TOG_INV_Q16_LUT[n];
}

int64_t tog_sym_round_rshift(int64_t val, int sh) {
    if (sh <= 0) {
        return val;
    }
    int64_t half = ((int64_t)1) << (sh - 1);
    if (val >= 0) {
        return (val + half) >> sh;
    }
    return -((-val + half) >> sh);
}

int32_t tog_frac_div_sat1_round(int64_t numer, int64_t denom, int frac_bits) {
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
    uint64_t rem = n << fb;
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

int32_t tog_ratio_q8_clamp_2x(int32_t num, int32_t den) {
    if (num <= 0 || den <= 0) return 256;
    if ((int64_t)num >= ((int64_t)den << 1)) return 512;
    if (((int64_t)num << 1) <= (int64_t)den) return 128;
    int32_t r = tog_frac_div_sat1_round((int64_t)num, ((int64_t)den) << 1, 9);
    return i32_clamp(r, 128, 512);
}

/* 0-multiplier CSD 3x7 zero-mean bandpass filter (2 Line Buffers) */
TogFilterMeta tog_filter_bandpass3x7(
    const int16_t *raw, int w, int h, int stride,
    int shift_bits, int feat_bits, int16_t *out_feat)
{
    TogFilterMeta meta = { 0, 0, 0, 0, 0, 0 };
    if (w <= 6 || h <= 2) return meta;

    const int fw = w - 6;
    const int fh = h - 2;
    const int32_t lim = (1 << (feat_bits - 1)) - 1;
    const int32_t s20_hi = (1 << 19) - 1;
    const int32_t s20_lo = -(1 << 19);

    meta.feat_w = fw;
    meta.feat_h = fh;
    meta.total_pix = fw * fh;

    for (int y = 0; y < fh; ++y) {
        const int16_t *r0 = raw + (y + 0) * stride;
        const int16_t *r1 = raw + (y + 1) * stride;
        const int16_t *r2 = raw + (y + 2) * stride;
        int16_t *dst = out_feat + y * fw;

        for (int x = 0; x < fw; ++x) {
            int32_t s1 = (int32_t)r0[x + 0] + r0[x + 6]
                       + r2[x + 0] + r2[x + 6]
                       + r1[x + 0] + r1[x + 6];
            int32_t s11 = (int32_t)r0[x + 1] + r0[x + 5]
                        + r2[x + 1] + r2[x + 5];
            int32_t s15 = (int32_t)r0[x + 2] + r0[x + 4]
                        + r2[x + 2] + r2[x + 4];
            int32_t s7  = (int32_t)r0[x + 3] + r2[x + 3]
                        + r1[x + 2] + r1[x + 4];
            int32_t s17  = (int32_t)r1[x + 1] + r1[x + 5];
            int32_t s116 = (int32_t)r1[x + 3];

            int32_t t7   = (s7 << 3) - s7;
            int32_t t11  = (s11 << 3) + (s11 << 1) + s11;
            int32_t t15  = (s15 << 4) - s15;
            int32_t t17  = (s17 << 4) + s17;
            int32_t t116 = (s116 << 7) - (s116 << 3) - (s116 << 2);
            int32_t acc  = t116 + t7 - s1 - t11 - t15 - t17;

            int32_t aabs = i32_abs(acc);
            if (aabs > meta.max_acc) meta.max_acc = aabs;
            if (acc > s20_hi || acc < s20_lo) meta.ovf_cnt++;

            int32_t q = (int32_t)tog_sym_round_rshift(acc, shift_bits);
            if (q > lim || q < -lim) meta.sat_cnt++;
            dst[x] = (int16_t)i32_clamp(q, -lim, lim);
        }
    }
    return meta;
}

/* Internal 3x3 4-corner core operating on int32_t input (for optnavi_ctrl cascade) */
static TogFilterMeta corner3x3_core_i32(
    const int32_t *src, int w, int h, int stride,
    int shift_bits, int feat_bits, int flat_bias, int acc_bits, int16_t *out_feat)
{
    TogFilterMeta meta = { 0, 0, 0, 0, 0, 0 };
    if (w <= 2 || h <= 2) return meta;

    const int fw = w - 2;
    const int fh = h - 2;
    const int32_t lim = (1 << (feat_bits - 1)) - 1;
    const int32_t acc_hi = (1 << (acc_bits - 1)) - 1;
    const int32_t acc_lo = -(1 << (acc_bits - 1));

    meta.feat_w = fw;
    meta.feat_h = fh;
    meta.total_pix = fw * fh;

    for (int y = 0; y < fh; ++y) {
        const int32_t *r0 = src + (y + 0) * stride;
        const int32_t *r1 = src + (y + 1) * stride;
        const int32_t *r2 = src + (y + 2) * stride;
        int16_t *dst = out_feat + y * fw;

        for (int x = 0; x < fw; ++x) {
            int32_t c2   = r1[x + 1] << 1;
            int32_t c000 = c2 - r0[x + 1] - r2[x + 1];
            int32_t c090 = c2 - r1[x + 0] - r1[x + 2];
            int32_t c045 = c2 - r0[x + 0] - r2[x + 2];
            int32_t c135 = c2 - r0[x + 2] - r2[x + 0];

            int32_t no_align = (int32_t)tog_sym_round_rshift((int64_t)c045 + c135, 1);
            int32_t a0 = i32_abs(c000);
            int32_t a1 = i32_abs(c045);
            int32_t a2 = i32_abs(c090);
            int32_t a3 = i32_abs(c135);

            int32_t max_abs = a0;
            if (a1 > max_abs) max_abs = a1;
            if (a2 > max_abs) max_abs = a2;
            if (a3 > max_abs) max_abs = a3;

            int32_t min_abs = a0;
            if (a1 < min_abs) min_abs = a1;
            if (a2 < min_abs) min_abs = a2;
            if (a3 < min_abs) min_abs = a3;

            int32_t out = ((max_abs - min_abs) > (i32_abs(no_align) + flat_bias))
                        ? min_abs : no_align;

            int32_t oabs = i32_abs(out);
            if (oabs > meta.max_acc) meta.max_acc = oabs;
            if (out > acc_hi || out < acc_lo) meta.ovf_cnt++;

            int32_t q = (int32_t)tog_sym_round_rshift(out, shift_bits);
            if (q > lim || q < -lim) meta.sat_cnt++;
            dst[x] = (int16_t)i32_clamp(q, -lim, lim);
        }
    }
    return meta;
}

TogFilterMeta tog_filter_corner3x3(
    const int16_t *raw, int w, int h, int stride,
    int shift_bits, int feat_bits, int flat_bias, int acc_bits, int16_t *out_feat)
{
    TogFilterMeta meta = { 0, 0, 0, 0, 0, 0 };
    if (w <= 2 || h <= 2) return meta;

    const int fw = w - 2;
    const int fh = h - 2;
    const int32_t lim = (1 << (feat_bits - 1)) - 1;
    const int32_t acc_hi = (1 << (acc_bits - 1)) - 1;
    const int32_t acc_lo = -(1 << (acc_bits - 1));

    meta.feat_w = fw;
    meta.feat_h = fh;
    meta.total_pix = fw * fh;

    for (int y = 0; y < fh; ++y) {
        const int16_t *r0 = raw + (y + 0) * stride;
        const int16_t *r1 = raw + (y + 1) * stride;
        const int16_t *r2 = raw + (y + 2) * stride;
        int16_t *dst = out_feat + y * fw;

        for (int x = 0; x < fw; ++x) {
            int32_t c2   = ((int32_t)r1[x + 1]) << 1;
            int32_t c000 = c2 - (int32_t)r0[x + 1] - (int32_t)r2[x + 1];
            int32_t c090 = c2 - (int32_t)r1[x + 0] - (int32_t)r1[x + 2];
            int32_t c045 = c2 - (int32_t)r0[x + 0] - (int32_t)r2[x + 2];
            int32_t c135 = c2 - (int32_t)r0[x + 2] - (int32_t)r2[x + 0];

            int32_t no_align = (int32_t)tog_sym_round_rshift((int64_t)c045 + c135, 1);
            int32_t a0 = i32_abs(c000);
            int32_t a1 = i32_abs(c045);
            int32_t a2 = i32_abs(c090);
            int32_t a3 = i32_abs(c135);

            int32_t max_abs = a0;
            if (a1 > max_abs) max_abs = a1;
            if (a2 > max_abs) max_abs = a2;
            if (a3 > max_abs) max_abs = a3;

            int32_t min_abs = a0;
            if (a1 < min_abs) min_abs = a1;
            if (a2 < min_abs) min_abs = a2;
            if (a3 < min_abs) min_abs = a3;

            int32_t out = ((max_abs - min_abs) > (i32_abs(no_align) + flat_bias))
                        ? min_abs : no_align;

            int32_t oabs = i32_abs(out);
            if (oabs > meta.max_acc) meta.max_acc = oabs;
            if (out > acc_hi || out < acc_lo) meta.ovf_cnt++;

            int32_t q = (int32_t)tog_sym_round_rshift(out, shift_bits);
            if (q > lim || q < -lim) meta.sat_cnt++;
            dst[x] = (int16_t)i32_clamp(q, -lim, lim);
        }
    }
    return meta;
}

TogFilterMeta tog_filter_box2_saddle3(
    const int16_t *raw, int w, int h, int stride,
    int shift_bits, int feat_bits, int32_t *scratch_i32, int16_t *out_feat)
{
    TogFilterMeta meta = { 0, 0, 0, 0, 0, 0 };
    if (w <= 3 || h <= 3) return meta;

    const int bw = w - 1;
    const int bh = h - 1;
    for (int y = 0; y < bh; ++y) {
        const int16_t *r0 = raw + (y + 0) * stride;
        const int16_t *r1 = raw + (y + 1) * stride;
        int32_t *bd = scratch_i32 + y * bw;
        for (int x = 0; x < bw; ++x) {
            bd[x] = (int32_t)r0[x] + r0[x + 1] + r1[x] + r1[x + 1];
        }
    }

    const int fw = w - 3;
    const int fh = h - 3;
    const int32_t lim = (1 << (feat_bits - 1)) - 1;
    meta.feat_w = fw;
    meta.feat_h = fh;
    meta.total_pix = fw * fh;

    for (int y = 0; y < fh; ++y) {
        const int32_t *b0 = scratch_i32 + (y + 0) * bw;
        const int32_t *b2 = scratch_i32 + (y + 2) * bw;
        int16_t *dst = out_feat + y * fw;
        for (int x = 0; x < fw; ++x) {
            int32_t s = (b0[x + 2] + b2[x + 0]) - (b0[x + 0] + b2[x + 2]);
            int32_t sabs = i32_abs(s);
            if (sabs > meta.max_acc) meta.max_acc = sabs;
            if (s > 32767 || s < -32768) meta.ovf_cnt++;
            int32_t q = (int32_t)tog_sym_round_rshift(s, shift_bits);
            if (q > lim || q < -lim) meta.sat_cnt++;
            dst[x] = (int16_t)i32_clamp(q, -lim, lim);
        }
    }
    return meta;
}

TogFilterMeta tog_filter_optnavi_ctrl(
    const int16_t *raw, int w, int h, int stride,
    int shift_bits, int feat_bits, int flat_bias, int32_t *scratch_i32, int16_t *out_feat)
{
    TogFilterMeta meta = { 0, 0, 0, 0, 0, 0 };
    if (w <= 5 || h <= 5) return meta;

    const int bw = w - 1;
    const int bh = h - 1;
    int32_t box_buf[TOG_MAX_PIXELS];
    for (int y = 0; y < bh; ++y) {
        const int16_t *r0 = raw + (y + 0) * stride;
        const int16_t *r1 = raw + (y + 1) * stride;
        int32_t *bd = box_buf + y * bw;
        for (int x = 0; x < bw; ++x) {
            bd[x] = (int32_t)r0[x] + r0[x + 1] + r1[x] + r1[x + 1];
        }
    }

    const int sw = w - 3;
    const int sh = h - 3;
    for (int y = 0; y < sh; ++y) {
        const int32_t *b0 = box_buf + (y + 0) * bw;
        const int32_t *b2 = box_buf + (y + 2) * bw;
        int32_t *sd = scratch_i32 + y * sw;
        for (int x = 0; x < sw; ++x) {
            sd[x] = (b0[x + 2] + b2[x + 0]) - (b0[x + 0] + b2[x + 2]);
        }
    }

    return corner3x3_core_i32(scratch_i32, sw, sh, sw, shift_bits, feat_bits, flat_bias, 20, out_feat);
}

TogFilterMeta tog_filter_bandpass3x7_r0(
    const int16_t *raw, int w, int h, int stride,
    int shift_bits, int feat_bits, int16_t *out_feat)
{
    TogFilterMeta meta = { 0, 0, 0, 0, 0, 0 };
    if (w <= 6 || h <= 2) return meta;
    const int fw = w - 6;
    const int fh = h - 2;
    const int32_t lim = (1 << (feat_bits - 1)) - 1;
    meta.feat_w = fw;
    meta.feat_h = fh;
    meta.total_pix = fw * fh;

    for (int y = 0; y < fh; ++y) {
        const int16_t *r0 = raw + (y + 0) * stride;
        const int16_t *r1 = raw + (y + 1) * stride;
        const int16_t *r2 = raw + (y + 2) * stride;
        int16_t *dst = out_feat + y * fw;
        for (int x = 0; x < fw; ++x) {
            int32_t s0_p4  = (int32_t)r0[x + 0] + r0[x + 6] + r2[x + 0] + r2[x + 6];
            int32_t s0_m4  = (int32_t)r0[x + 1] + r0[x + 5] + r2[x + 1] + r2[x + 5];
            int32_t s0_m8  = (int32_t)r0[x + 2] + r0[x + 4] + r2[x + 2] + r2[x + 4];
            int32_t s0_p16 = (int32_t)r0[x + 3] + r2[x + 3];

            int32_t s1_p6  = (int32_t)r1[x + 0] + r1[x + 6];
            int32_t s1_m20 = (int32_t)r1[x + 1] + r1[x + 5];
            int32_t s1_p28 = (int32_t)r1[x + 3];

            int32_t acc = (s0_p16 << 4) + (s0_p4 << 2) - (s0_m4 << 2) - (s0_m8 << 3)
                        + (s1_p28 << 5) - (s1_p28 << 2)
                        + (s1_p6 << 2) + (s1_p6 << 1)
                        - (s1_m20 << 4) - (s1_m20 << 2);

            int32_t aabs = i32_abs(acc);
            if (aabs > meta.max_acc) meta.max_acc = aabs;
            if (acc > ((1 << 19) - 1) || acc < -(1 << 19)) meta.ovf_cnt++;
            int32_t q = (int32_t)tog_sym_round_rshift(acc, shift_bits);
            if (q > lim || q < -lim) meta.sat_cnt++;
            dst[x] = (int16_t)i32_clamp(q, -lim, lim);
        }
    }
    return meta;
}

static void fill_box2_i32(const int16_t *raw, int w, int h, int stride, int32_t *scratch_i32)
{
    const int bw = w - 1;
    const int bh = h - 1;
    for (int y = 0; y < bh; ++y) {
        const int16_t *r0 = raw + (y + 0) * stride;
        const int16_t *r1 = raw + (y + 1) * stride;
        int32_t *bd = scratch_i32 + y * bw;
        for (int x = 0; x < bw; ++x) {
            bd[x] = (int32_t)r0[x] + r0[x + 1] + r1[x] + r1[x + 1];
        }
    }
}

TogFilterMeta tog_filter_box2_lap4(
    const int16_t *raw, int w, int h, int stride,
    int shift_bits, int feat_bits, int32_t *scratch_i32, int16_t *out_feat)
{
    TogFilterMeta meta = { 0, 0, 0, 0, 0, 0 };
    if (w <= 3 || h <= 3) return meta;
    fill_box2_i32(raw, w, h, stride, scratch_i32);

    const int bw = w - 1;
    const int fw = w - 3;
    const int fh = h - 3;
    const int32_t lim = (1 << (feat_bits - 1)) - 1;
    meta.feat_w = fw;
    meta.feat_h = fh;
    meta.total_pix = fw * fh;

    for (int y = 0; y < fh; ++y) {
        const int32_t *b0 = scratch_i32 + (y + 0) * bw;
        const int32_t *b1 = scratch_i32 + (y + 1) * bw;
        const int32_t *b2 = scratch_i32 + (y + 2) * bw;
        int16_t *dst = out_feat + y * fw;
        for (int x = 0; x < fw; ++x) {
            int32_t acc = (b1[x + 1] << 2) - b0[x + 1] - b2[x + 1] - b1[x + 0] - b1[x + 2];
            int32_t aabs = i32_abs(acc);
            if (aabs > meta.max_acc) meta.max_acc = aabs;
            if (acc > 32767 || acc < -32768) meta.ovf_cnt++;
            int32_t q = (int32_t)tog_sym_round_rshift(acc, shift_bits);
            if (q > lim || q < -lim) meta.sat_cnt++;
            dst[x] = (int16_t)i32_clamp(q, -lim, lim);
        }
    }
    return meta;
}

TogFilterMeta tog_filter_box2_lap8(
    const int16_t *raw, int w, int h, int stride,
    int shift_bits, int feat_bits, int32_t *scratch_i32, int16_t *out_feat)
{
    TogFilterMeta meta = { 0, 0, 0, 0, 0, 0 };
    if (w <= 3 || h <= 3) return meta;
    fill_box2_i32(raw, w, h, stride, scratch_i32);

    const int bw = w - 1;
    const int fw = w - 3;
    const int fh = h - 3;
    const int32_t lim = (1 << (feat_bits - 1)) - 1;
    meta.feat_w = fw;
    meta.feat_h = fh;
    meta.total_pix = fw * fh;

    for (int y = 0; y < fh; ++y) {
        const int32_t *b0 = scratch_i32 + (y + 0) * bw;
        const int32_t *b1 = scratch_i32 + (y + 1) * bw;
        const int32_t *b2 = scratch_i32 + (y + 2) * bw;
        int16_t *dst = out_feat + y * fw;
        for (int x = 0; x < fw; ++x) {
            int32_t ring8 = b0[x + 0] + b0[x + 1] + b0[x + 2]
                          + b1[x + 0]             + b1[x + 2]
                          + b2[x + 0] + b2[x + 1] + b2[x + 2];
            int32_t acc = (b1[x + 1] << 3) - ring8;
            int32_t aabs = i32_abs(acc);
            if (aabs > meta.max_acc) meta.max_acc = aabs;
            if (acc > ((1 << 17) - 1) || acc < -(1 << 17)) meta.ovf_cnt++;
            int32_t q = (int32_t)tog_sym_round_rshift(acc, shift_bits);
            if (q > lim || q < -lim) meta.sat_cnt++;
            dst[x] = (int16_t)i32_clamp(q, -lim, lim);
        }
    }
    return meta;
}

TogFilterMeta tog_filter_dog5x5_zn(
    const int16_t *raw, int w, int h, int stride,
    int shift_bits, int feat_bits, int16_t *out_feat)
{
    TogFilterMeta meta = { 0, 0, 0, 0, 0, 0 };
    if (w <= 4 || h <= 4) return meta;
    const int fw = w - 4;
    const int fh = h - 4;
    const int32_t lim = (1 << (feat_bits - 1)) - 1;
    meta.feat_w = fw;
    meta.feat_h = fh;
    meta.total_pix = fw * fh;

    for (int y = 0; y < fh; ++y) {
        const int16_t *r0 = raw + (y + 0) * stride;
        const int16_t *r1 = raw + (y + 1) * stride;
        const int16_t *r2 = raw + (y + 2) * stride;
        const int16_t *r3 = raw + (y + 3) * stride;
        const int16_t *r4 = raw + (y + 4) * stride;
        int16_t *dst = out_feat + y * fw;
        for (int x = 0; x < fw; ++x) {
            int32_t s_p8 = (int32_t)r2[x + 2];
            int32_t s_p2 = (int32_t)r1[x + 2] + r3[x + 2] + r2[x + 1] + r2[x + 3];
            int32_t s_m1 = (int32_t)r0[x + 1] + r0[x + 3] + r1[x + 0] + r1[x + 4]
                         + r3[x + 0] + r3[x + 4] + r4[x + 1] + r4[x + 3];
            int32_t s_m2 = (int32_t)r0[x + 2] + r4[x + 2] + r2[x + 0] + r2[x + 4];
            int32_t acc = (s_p8 << 3) + (s_p2 << 1) - (s_m2 << 1) - s_m1;

            int32_t aabs = i32_abs(acc);
            if (aabs > meta.max_acc) meta.max_acc = aabs;
            if (acc > ((1 << 17) - 1) || acc < -(1 << 17)) meta.ovf_cnt++;
            int32_t q = (int32_t)tog_sym_round_rshift(acc, shift_bits);
            if (q > lim || q < -lim) meta.sat_cnt++;
            dst[x] = (int16_t)i32_clamp(q, -lim, lim);
        }
    }
    return meta;
}

TogFilterMeta tog_filter_wide_dog5x5(
    const int16_t *raw, int w, int h, int stride,
    int shift_bits, int feat_bits, int16_t *out_feat)
{
    TogFilterMeta meta = { 0, 0, 0, 0, 0, 0 };
    if (w <= 4 || h <= 4) return meta;
    const int fw = w - 4;
    const int fh = h - 4;
    const int32_t lim = (1 << (feat_bits - 1)) - 1;
    meta.feat_w = fw;
    meta.feat_h = fh;
    meta.total_pix = fw * fh;

    for (int y = 0; y < fh; ++y) {
        const int16_t *r0 = raw + (y + 0) * stride;
        const int16_t *r1 = raw + (y + 1) * stride;
        const int16_t *r2 = raw + (y + 2) * stride;
        const int16_t *r3 = raw + (y + 3) * stride;
        const int16_t *r4 = raw + (y + 4) * stride;
        int16_t *dst = out_feat + y * fw;
        for (int x = 0; x < fw; ++x) {
            int32_t s_p8 = (int32_t)r2[x + 2];
            int32_t s_p4 = (int32_t)r1[x + 2] + r3[x + 2] + r2[x + 1] + r2[x + 3];
            int32_t s_p2 = (int32_t)r1[x + 1] + r1[x + 3] + r3[x + 1] + r3[x + 3];
            int32_t s_m1 = (int32_t)r0[x + 0] + r0[x + 4] + r4[x + 0] + r4[x + 4];
            int32_t s_m2 = (int32_t)r0[x + 1] + r0[x + 3] + r1[x + 0] + r1[x + 4]
                         + r3[x + 0] + r3[x + 4] + r4[x + 1] + r4[x + 3];
            int32_t s_m3 = (int32_t)r0[x + 2] + r4[x + 2] + r2[x + 0] + r2[x + 4];
            int32_t acc = (s_p8 << 3) + (s_p4 << 2) + (s_p2 << 1)
                        - s_m1 - (s_m2 << 1) - ((s_m3 << 1) + s_m3);

            int32_t aabs = i32_abs(acc);
            if (aabs > meta.max_acc) meta.max_acc = aabs;
            if (acc > ((1 << 17) - 1) || acc < -(1 << 17)) meta.ovf_cnt++;
            int32_t q = (int32_t)tog_sym_round_rshift(acc, shift_bits);
            if (q > lim || q < -lim) meta.sat_cnt++;
            dst[x] = (int16_t)i32_clamp(q, -lim, lim);
        }
    }
    return meta;
}
