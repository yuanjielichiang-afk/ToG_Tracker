/*
 * ==============================================================================
 * ToG Tracker C99 Core - Bit-True Pure-Integer Tracking Engine
 * ==============================================================================
 * 100% bit-exact port of FixedPointTracker in fixed_point_core.py.
 * Zero float, zero dynamic allocation (malloc-free), zero external libraries.
 */

#include "tog_tracker.h"
#include <string.h>
#include <stdio.h>
#include <stdlib.h>

static inline int32_t i32_abs(int32_t v) { return (v < 0) ? -v : v; }
static inline int64_t i64_abs(int64_t v) { return (v < 0) ? -v : v; }
static inline int32_t i32_min(int32_t a, int32_t b) { return (a < b) ? a : b; }
static inline int32_t i32_max(int32_t a, int32_t b) { return (a > b) ? a : b; }
static inline int32_t i32_clamp(int32_t v, int32_t lo, int32_t hi) {
    return (v < lo) ? lo : ((v > hi) ? hi : v);
}

static inline int32_t floor_rshift_i32(int32_t v, int sh) {
    if (v >= 0) return v >> sh;
    return -(((-v) + ((1 << sh) - 1)) >> sh);
}

static void build_sym_lag_pairs(TogTracker *t, int32_t max_lag) {
    int32_t L = i32_clamp(max_lag, 0, TOG_MAX_CSBC_LAG);
    int32_t n = 0;
    for (int32_t dy = -L; dy <= L; ++dy) {
        for (int32_t dx = -L; dx <= L; ++dx) {
            if (dy < 0 || (dy == 0 && dx < 0)) {
                t->sym_pairs[n].dy1      = (int8_t)dy;
                t->sym_pairs[n].dx1      = (int8_t)dx;
                t->sym_pairs[n].dy2      = (int8_t)(-dy);
                t->sym_pairs[n].dx2      = (int8_t)(-dx);
                t->sym_pairs[n].has_pair = 1;
                n++;
            }
        }
    }
    t->sym_pairs[n].dy1      = 0;
    t->sym_pairs[n].dx1      = 0;
    t->sym_pairs[n].dy2      = 0;
    t->sym_pairs[n].dx2      = 0;
    t->sym_pairs[n].has_pair = 0;
    n++;
    t->num_sym_pairs = n;
}

static void update_csbc_thresholds(TogTracker *t, int32_t bs00_q8) {
    if (bs00_q8 <= 0) {
        t->csbc_bs00_q8    = 0;
        t->th_coast_sc_q8  = 0;
        t->th_coast_var_q8 = 0;
        t->th_kf_var_q8    = 0;
        return;
    }
    int32_t bs00 = i32_max(1, bs00_q8);
    t->csbc_bs00_q8    = bs00;
    if (t->cfg.col_row_demean) {
        /*
         * After 0-SRAM 1D col+row FPN removal (-89% FPN var), residual 2D FPN is ~11% and
         * stationary temporal readout noise sits at cur_var ~= 10% * B00 (cross-term <n_ref, S> <= 5.4% * B00).
         * Gate just above the temporal noise floor (score >= 6.25% * B00, var >= 10.2% * B00) so
         * stationary textureless glass stays rock-still while ultra-clean moving dust still tracks!
         */
        t->th_coast_sc_q8  = i32_max(4, (int32_t)(((int64_t)bs00 * 16) >> 8));
        t->th_coast_var_q8 = i32_max(8, (int32_t)(((int64_t)bs00 * 26) >> 8));
        t->th_kf_var_q8    = i32_max(8, (int32_t)(((int64_t)bs00 * 26) >> 8));
    } else {
        t->th_coast_sc_q8  = (int32_t)(((int64_t)bs00 * 13) >> 8);
        t->th_coast_var_q8 = (int32_t)(((int64_t)bs00 * 8) >> 8);
        t->th_kf_var_q8    = (int32_t)(((int64_t)bs00 * 20) >> 8);
    }
}

static void check_bs_s24_overflow(TogTracker *t) {
    if (!t->has_bs_table) return;
    const int32_t s24_hi = (1 << 23) - 1;
    const int32_t s24_lo = -(1 << 23);
    const int32_t side = 2 * t->csbc_max_lag + 1;
    const int32_t total = side * side;
    for (int32_t i = 0; i < total; ++i) {
        if (t->bs_table_q8[i] > s24_hi) {
            t->overflow_count++;
            t->bs_table_q8[i] = s24_hi;
        } else if (t->bs_table_q8[i] < s24_lo) {
            t->overflow_count++;
            t->bs_table_q8[i] = s24_lo;
        }
    }
}

static void reset_csbc_scan_state(TogTracker *t) {
    t->csbc_scan_active   = false;
    t->csbc_scan_idx      = 0;
    t->csbc_scan_sub_idx  = 0;
    t->csbc_scan_max_raw  = -(1 << 30);
    t->csbc_scan_max_asym = 0;
    t->csbc_scan_pair_tmp = 0;
    memset(t->csbc_obs_buf, 0, sizeof(t->csbc_obs_buf));
}

static void apply_surface_profile(TogTracker *t, TogSurfaceType surf) {
    if (surf == TOG_SURFACE_DESK) {
        t->active_surface = TOG_SURFACE_DESK;
        t->active_filter  = TOG_FILTER_CORNER3X3;
        t->feat_bits      = 4;
        t->feat_shift     = 2;
        t->has_bs_table   = false;
        int64_t kf_q8 = (int64_t)t->cfg.keyframe_dist_q8;
        int64_t mx_q8 = 6 * 256;
        t->kf_d2_q16  = kf_q8 * kf_q8;
        t->max_d2_q16 = mx_q8 * mx_q8;
    } else {
        t->active_surface = TOG_SURFACE_GLASS;
        t->active_filter  = t->glass_filter_type;
        t->feat_bits      = t->glass_feat_bits;
        t->feat_shift     = t->glass_feat_shift;
        t->has_bs_table   = t->has_glass_bs_table;
        if (t->has_bs_table) {
            int32_t L = t->csbc_max_lag;
            int32_t side = 2 * L + 1;
            if ((t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_COLD && t->csbc_warmup_done_frame < 0) ||
                (t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_ZERO_ANCHOR_COLD && !t->bs_valid)) {
                t->base_bs00_q8 = 0;
                update_csbc_thresholds(t, 1);
            } else {
                t->base_bs00_q8 = i32_max(1, t->bs_table_q8[L * side + L]);
                update_csbc_thresholds(t, t->base_bs00_q8);
            }
            int64_t kf_q8 = i32_min(t->cfg.keyframe_dist_q8, 2 * 256);
            int64_t mx_q8 = i32_min(6 * 256, i32_max(640, (L * 256) - 128));
            t->kf_d2_q16  = kf_q8 * kf_q8;
            t->max_d2_q16 = mx_q8 * mx_q8;
        } else {
            int64_t kf_q8 = (int64_t)t->cfg.keyframe_dist_q8;
            int64_t mx_q8 = 6 * 256;
            t->kf_d2_q16  = kf_q8 * kf_q8;
            t->max_d2_q16 = mx_q8 * mx_q8;
        }
    }
}

static void preprocess_frame(
    TogTracker *t, const int16_t *raw, int w, int h, int stride,
    int16_t *out_feat, int32_t *out_fw, int32_t *out_fh, int32_t *out_sat_cnt)
{
    int eff_bits  = t->feat_bits;
    int eff_shift = t->feat_shift;
    int post_sh   = 0;
    if (t->cfg.col_row_demean && t->active_surface == TOG_SURFACE_GLASS && t->feat_bits < 8) {
        post_sh   = i32_min(t->feat_shift, 8 - t->feat_bits);
        eff_bits  = t->feat_bits + post_sh;
        eff_shift = t->feat_shift - post_sh;
    }

    TogFilterMeta meta;
    switch (t->active_filter) {
    case TOG_FILTER_CORNER3X3:
        meta = tog_filter_corner3x3(
            raw, w, h, stride, eff_shift, eff_bits, t->cfg.corner_flat_bias, 16, out_feat);
        break;
    case TOG_FILTER_OPTNAVI_CTRL:
        meta = tog_filter_optnavi_ctrl(
            raw, w, h, stride, eff_shift, eff_bits, 0, t->scratch_i32, out_feat);
        break;
    case TOG_FILTER_BOX2_SADDLE3:
        meta = tog_filter_box2_saddle3(
            raw, w, h, stride, eff_shift, eff_bits, t->scratch_i32, out_feat);
        break;
    case TOG_FILTER_BANDPASS3X7_R0:
        meta = tog_filter_bandpass3x7_r0(
            raw, w, h, stride, eff_shift, eff_bits, out_feat);
        break;
    case TOG_FILTER_BOX2_LAP4:
        meta = tog_filter_box2_lap4(
            raw, w, h, stride, eff_shift, eff_bits, t->scratch_i32, out_feat);
        break;
    case TOG_FILTER_BOX2_LAP8:
        meta = tog_filter_box2_lap8(
            raw, w, h, stride, eff_shift, eff_bits, t->scratch_i32, out_feat);
        break;
    case TOG_FILTER_DOG5X5_ZN:
        meta = tog_filter_dog5x5_zn(
            raw, w, h, stride, eff_shift, eff_bits, out_feat);
        break;
    case TOG_FILTER_WIDE_DOG5X5:
        meta = tog_filter_wide_dog5x5(
            raw, w, h, stride, eff_shift, eff_bits, out_feat);
        break;
    case TOG_FILTER_BANDPASS3X7:
    default:
        meta = tog_filter_bandpass3x7(
            raw, w, h, stride, eff_shift, eff_bits, out_feat);
        break;
    }

    t->sat_pixels += (uint64_t)meta.sat_cnt;
    t->total_feature_pixels += (uint64_t)meta.total_pix;
    if (meta.max_acc > t->max_filter_acc) t->max_filter_acc = meta.max_acc;
    t->overflow_count += (uint32_t)meta.ovf_cnt;

    /*
     * Optional 0-SRAM, 0-Division Instantaneous 1D Column + Row FPN Cancellation:
     * Removes ~89% of CMOS column/row readout FPN on Frame 0 using INV_Q16 LUT multiply-shift,
     * boosting wiped-glass dust SNR by ~8x without any 2D FPN map SRAM!
     */
    if (t->cfg.col_row_demean && t->active_surface == TOG_SURFACE_GLASS && meta.feat_w >= 4 && meta.feat_h >= 4) {
        const int fw = meta.feat_w;
        const int fh = meta.feat_h;
        const int32_t inv_h = tog_inv_q16(fh);
        const int32_t inv_w = tog_inv_q16(fw);
        const int32_t lim   = (1 << (t->feat_bits - 1)) - 1;
        int32_t col_sum[TOG_MAX_ROI_W];
        for (int x = 0; x < fw; ++x) col_sum[x] = 0;
        for (int y = 0; y < fh; ++y) {
            const int16_t *row = out_feat + y * fw;
            for (int x = 0; x < fw; ++x) col_sum[x] += (int32_t)row[x];
        }
        int16_t col_mean[TOG_MAX_ROI_W];
        for (int x = 0; x < fw; ++x) {
            col_mean[x] = (int16_t)tog_sym_round_rshift((int64_t)col_sum[x] * inv_h, 16);
        }
        for (int y = 0; y < fh; ++y) {
            int16_t *row = out_feat + y * fw;
            int32_t rsum = 0;
            for (int x = 0; x < fw; ++x) {
                int32_t v = (int32_t)row[x] - (int32_t)col_mean[x];
                row[x] = (int16_t)v;
                rsum += v;
            }
            int32_t rmean = (int32_t)tog_sym_round_rshift((int64_t)rsum * inv_w, 16);
            for (int x = 0; x < fw; ++x) {
                int32_t v = (int32_t)row[x] - rmean;
                if (post_sh > 0) v = (int32_t)tog_sym_round_rshift(v, post_sh);
                row[x] = (int16_t)i32_clamp(v, -lim, lim);
            }
        }
    }

    *out_fw = meta.feat_w;
    *out_fh = meta.feat_h;
    if (out_sat_cnt) *out_sat_cnt = meta.sat_cnt;
}

static int32_t compute_squal_lap_var_q8(const int16_t *feat, int w, int h, uint32_t *ovf_out) {
    if (h < 4 || w < 4) return 0;
    const int lw = w - 2;
    const int lh = h - 2;
    const int32_t iw = tog_inv_q16(lw);
    const int32_t ih = tog_inv_q16(lh);

    int64_t sum_l = 0;
    int64_t sum_l2 = 0;
    for (int y = 1; y < h - 1; ++y) {
        const int16_t *r0 = feat + (y - 1) * w;
        const int16_t *r1 = feat + (y + 0) * w;
        const int16_t *r2 = feat + (y + 1) * w;
        for (int x = 1; x < w - 1; ++x) {
            int32_t lap = (((int32_t)r1[x]) << 2) - r0[x] - r2[x] - r1[x - 1] - r1[x + 1];
            int32_t lap_s = (int32_t)tog_sym_round_rshift(lap, 2);
            sum_l += lap_s;
            sum_l2 += (int64_t)lap_s * lap_s;
        }
    }

    if (i64_abs(sum_l2) > (((int64_t)1 << 31) - 1)) (*ovf_out)++;
    int64_t mul_l2 = sum_l2 * iw;
    if (i64_abs(mul_l2) > (((int64_t)1 << 39) - 1)) (*ovf_out)++;

    int64_t avg_l2 = tog_sym_round_rshift(tog_sym_round_rshift(mul_l2, 12) * ih, 12);
    int64_t avg_l  = tog_sym_round_rshift(tog_sym_round_rshift(sum_l * iw, 12) * ih, 12);
    int64_t val = avg_l2 - tog_sym_round_rshift(avg_l * avg_l, 8);
    return (val > 0) ? (int32_t)val : 0;
}

static int64_t eval_cov_fixed_q8(
    TogTracker *t, const int16_t *ref_i, const int16_t *cur_i,
    int32_t ux, int32_t uy, bool apply_csbc)
{
    const int32_t w = t->feat_w;
    const int32_t h = t->feat_h;
    const int32_t y1 = i32_max(0, -uy);
    const int32_t y2 = i32_min(h, h - uy);
    const int32_t x1 = i32_max(0, -ux);
    const int32_t x2 = i32_min(w, w - ux);
    const int32_t rw = x2 - x1;
    const int32_t rh = y2 - y1;
    if (rh < 8 || rw < 8) {
        return -(((int64_t)1) << 30);
    }

    int64_t sum_rc = 0;
    int64_t sum_r  = 0;
    int64_t sum_c  = 0;

    if (t->cfg.zero_mean_cov) {
        for (int32_t y = y1; y < y2; ++y) {
            const int16_t *pr = ref_i + y * w + x1;
            const int16_t *pc = cur_i + (y + uy) * w + (x1 + ux);
            for (int32_t k = 0; k < rw; ++k) {
                int32_t rv = pr[k];
                int32_t cv = pc[k];
                sum_rc += (int64_t)(rv * cv);
                sum_r  += rv;
                sum_c  += cv;
            }
        }
    } else {
        for (int32_t y = y1; y < y2; ++y) {
            const int16_t *pr = ref_i + y * w + x1;
            const int16_t *pc = cur_i + (y + uy) * w + (x1 + ux);
            for (int32_t k = 0; k < rw; ++k) {
                sum_rc += (int64_t)((int32_t)pr[k] * (int32_t)pc[k]);
            }
        }
    }

    int64_t abs_rc = i64_abs(sum_rc);
    if (abs_rc > t->max_corr_acc) t->max_corr_acc = (int32_t)abs_rc;
    if (sum_rc > ((1 << 25) - 1) || sum_rc < -(1 << 25)) {
        t->overflow_count++;
    }

    const int64_t iw = tog_inv_q16(rw);
    const int64_t ih = tog_inv_q16(rh);
    const int64_t mul_w = sum_rc * iw;
    const int64_t abs_mul_w = i64_abs(mul_w);
    if (abs_mul_w > t->max_mul_acc) t->max_mul_acc = abs_mul_w;
    if (abs_mul_w > ((((int64_t)1) << 39) - 1)) {
        t->overflow_count++;
    }

    int64_t avg_rc_q8 = tog_sym_round_rshift(tog_sym_round_rshift(mul_w, 12) * ih, 12);
    int64_t cov_q8;
    if (t->cfg.zero_mean_cov) {
        int64_t avg_r_q8 = tog_sym_round_rshift(tog_sym_round_rshift(sum_r * iw, 12) * ih, 12);
        int64_t avg_c_q8 = tog_sym_round_rshift(tog_sym_round_rshift(sum_c * iw, 12) * ih, 12);
        cov_q8 = avg_rc_q8 - tog_sym_round_rshift(avg_r_q8 * avg_c_q8, 8);
    } else {
        cov_q8 = avg_rc_q8;
    }

    if (apply_csbc && t->has_bs_table) {
        const int32_t L = t->csbc_max_lag;
        if ((i32_abs(ux) <= L && i32_abs(uy) <= L) || t->cfg.csbc_cold_robust) {
            const int32_t cx = i32_clamp(ux, -L, L);
            const int32_t cy = i32_clamp(uy, -L, L);
            const int32_t side = 2 * L + 1;
            int64_t bval = t->bs_table_q8[(cy + L) * side + (cx + L)];
            if (t->frame_ae_scale_q8 != 256) {
                bval = tog_sym_round_rshift(bval * t->frame_ae_scale_q8, 8);
            }
            cov_q8 -= bval;
        }
    }
    return cov_q8;
}

static int64_t eval_cov_mini_anchor_q8(
    TogTracker *t, const int16_t *mini_a, int32_t x0, int32_t y0, int32_t mw, int32_t mh,
    const int16_t *cur_i, int32_t fw, int32_t fh, int32_t ux, int32_t uy)
{
    int32_t r1 = i32_max(0, -(y0 + uy));
    int32_t r2 = i32_min(mh, fh - (y0 + uy));
    int32_t c1 = i32_max(0, -(x0 + ux));
    int32_t c2 = i32_min(mw, fw - (x0 + ux));

    int32_t rw_m = c2 - c1;
    int32_t rh_m = r2 - r1;
    if (rh_m < 4 || rw_m < 4) return -(((int64_t)1) << 30);

    int64_t sum_rc = 0, sum_r = 0, sum_c = 0;
    const bool zm = t->cfg.zero_mean_cov;
    for (int32_t r = r1; r < r2; ++r) {
        const int16_t *pr = mini_a + r * mw + c1;
        const int16_t *pc = cur_i + (y0 + uy + r) * fw + (x0 + ux + c1);
        for (int32_t k = 0; k < rw_m; ++k) {
            int32_t vr = (int32_t)pr[k];
            int32_t vc = (int32_t)pc[k];
            sum_rc += (int64_t)(vr * vc);
            if (zm) {
                sum_r += vr;
                sum_c += vc;
            }
        }
    }

    int64_t abs_rc = i64_abs(sum_rc);
    if (abs_rc > t->max_corr_acc) t->max_corr_acc = (int32_t)abs_rc;
    if (sum_rc > ((1 << 25) - 1) || sum_rc < -(1 << 25)) t->overflow_count++;

    const int64_t iw = tog_inv_q16(rw_m);
    const int64_t ih = tog_inv_q16(rh_m);
    const int64_t mul_w = sum_rc * iw;
    const int64_t abs_mul_w = i64_abs(mul_w);
    if (abs_mul_w > t->max_mul_acc) t->max_mul_acc = abs_mul_w;
    if (abs_mul_w > ((((int64_t)1) << 39) - 1)) t->overflow_count++;

    int64_t avg_rc_q8 = tog_sym_round_rshift(tog_sym_round_rshift(mul_w, 12) * ih, 12);
    if (zm) {
        int64_t avg_r_q8 = tog_sym_round_rshift(tog_sym_round_rshift(sum_r * iw, 12) * ih, 12);
        int64_t avg_c_q8 = tog_sym_round_rshift(tog_sym_round_rshift(sum_c * iw, 12) * ih, 12);
        return avg_rc_q8 - tog_sym_round_rshift(avg_r_q8 * avg_c_q8, 8);
    }
    return avg_rc_q8;
}

static int64_t eval_cov_mini_anchor_self_q8(TogTracker *t, const int16_t *cur_i, int32_t fw, int32_t fh)
{
    int32_t mw = (fw + 1) >> 1;
    int32_t mh = (fh + 1) >> 1;
    int32_t x0 = (fw - mw) >> 1;
    int32_t y0 = (fh - mh) >> 1;
    if (mh < 4 || mw < 4) return -(((int64_t)1) << 30);

    int64_t sum_rc = 0, sum_r = 0;
    const bool zm = t->cfg.zero_mean_cov;
    for (int32_t r = 0; r < mh; ++r) {
        const int16_t *pc = cur_i + (y0 + r) * fw + x0;
        for (int32_t c = 0; c < mw; ++c) {
            int32_t v = (int32_t)pc[c];
            sum_rc += (int64_t)(v * v);
            if (zm) sum_r += v;
        }
    }

    int64_t abs_rc = i64_abs(sum_rc);
    if (abs_rc > t->max_corr_acc) t->max_corr_acc = (int32_t)abs_rc;
    if (sum_rc > ((1 << 25) - 1) || sum_rc < -(1 << 25)) t->overflow_count++;

    const int64_t iw = tog_inv_q16(mw);
    const int64_t ih = tog_inv_q16(mh);
    const int64_t mul_w = sum_rc * iw;
    const int64_t abs_mul_w = i64_abs(mul_w);
    if (abs_mul_w > t->max_mul_acc) t->max_mul_acc = abs_mul_w;
    if (abs_mul_w > ((((int64_t)1) << 39) - 1)) t->overflow_count++;

    int64_t avg_rc_q8 = tog_sym_round_rshift(tog_sym_round_rshift(mul_w, 12) * ih, 12);
    if (zm) {
        int64_t avg_r_q8 = tog_sym_round_rshift(tog_sym_round_rshift(sum_r * iw, 12) * ih, 12);
        return avg_rc_q8 - tog_sym_round_rshift(avg_r_q8 * avg_r_q8, 8);
    }
    return avg_rc_q8;
}

static void update_velocity_fixed(TogTracker *t, int32_t fdx_q8, int32_t fdy_q8, bool is_coasting) {
    if (is_coasting) {
        t->consec_coast++;
        t->coast_frames++;
        if (t->cfg.coast_decay_interval > 0 && (t->consec_coast % t->cfg.coast_decay_interval == 0)) {
            t->vx_q8 -= (int32_t)tog_sym_round_rshift(t->vx_q8, 3);
            t->vy_q8 -= (int32_t)tog_sym_round_rshift(t->vy_q8, 3);
        }
        return;
    }
    t->consec_coast = 0;

    int32_t cdx = i32_clamp(fdx_q8, -t->cfg.max_phys_v_q8, t->cfg.max_phys_v_q8);
    int32_t cdy = i32_clamp(fdy_q8, -t->cfg.max_phys_v_q8, t->cfg.max_phys_v_q8);
    int32_t ex = cdx - t->vx_q8;
    int32_t ey = cdy - t->vy_q8;
    int sh;
    if (i32_abs(ex) > t->cfg.max_accel_q8 || i32_abs(ey) > t->cfg.max_accel_q8) {
        t->spike_clamped_frames++;
        ex = i32_clamp(ex, -t->cfg.max_accel_q8, t->cfg.max_accel_q8);
        ey = i32_clamp(ey, -t->cfg.max_accel_q8, t->cfg.max_accel_q8);
        sh = 4;
    } else {
        sh = 2;
    }
    t->vx_q8 += (int32_t)tog_sym_round_rshift(ex, sh);
    t->vy_q8 += (int32_t)tog_sym_round_rshift(ey, sh);

    if (t->vx_q8 > 32767 || t->vx_q8 < -32768) {
        t->overflow_count++;
        t->vx_q8 = i32_clamp(t->vx_q8, -32768, 32767);
    }
    if (t->vy_q8 > 32767 || t->vy_q8 < -32768) {
        t->overflow_count++;
        t->vy_q8 = i32_clamp(t->vy_q8, -32768, 32767);
    }
}

static int32_t compute_ae_inv_scale_q8(const TogTracker *t, int32_t bg_a, int32_t bg_b, int32_t ref_cal_bg) {
    int32_t cal_bg = (ref_cal_bg > 0) ? ref_cal_bg : t->bg_cal_level;
    if (t->cfg.ae_scalar_mode == TOG_AE_SCALAR_RAW_SUM && cal_bg > 0 && bg_a > 0 && bg_b > 0) {
        int32_t ra  = tog_ratio_q8_clamp_2x(cal_bg, bg_a);
        int32_t rc2 = tog_ratio_q8_clamp_2x(cal_bg, bg_b);
        return i32_clamp((int32_t)tog_sym_round_rshift((int64_t)ra * rc2, 8), 64, 1024);
    }
    return 256;
}

static void unpack_sym_buf_to_grid(const TogTracker *t, int32_t *obs_grid) {
    const int32_t L = t->csbc_max_lag;
    const int32_t side = 2 * L + 1;
    memset(obs_grid, 0, sizeof(int32_t) * (size_t)(side * side));
    for (int32_t idx = 0; idx < t->num_sym_pairs; ++idx) {
        int32_t val = t->csbc_obs_buf[idx];
        const TogSymLagPair *p = &t->sym_pairs[idx];
        obs_grid[(p->dy1 + L) * side + (p->dx1 + L)] = val;
        if (p->has_pair) {
            obs_grid[(p->dy2 + L) * side + (p->dx2 + L)] = val;
        }
    }
}

static bool advance_sym_csbc_scan(
    TogTracker *t, const int16_t *feat_a, const int16_t *feat_b,
    int32_t bg_a, int32_t bg_b, int32_t budget_evals, int32_t ref_cal_bg,
    bool use_mini_anchor, int32_t *out_obs_grid, bool *out_clean_peak_sym)
{
    if (budget_evals <= 0) return false;
    if (!t->csbc_scan_active) {
        reset_csbc_scan_state(t);
        t->csbc_scan_active = true;
    }

    int32_t inv_sc_q8 = compute_ae_inv_scale_q8(t, bg_a, bg_b, ref_cal_bg);
    int32_t rem = budget_evals;

    while (rem > 0 && t->csbc_scan_idx < t->num_sym_pairs) {
        const TogSymLagPair *p = &t->sym_pairs[t->csbc_scan_idx];
        if (!p->has_pair) {
            int64_t v1 = use_mini_anchor
                ? eval_cov_mini_anchor_q8(t, feat_a, t->anchor_mini_x0, t->anchor_mini_y0, t->anchor_mini_w, t->anchor_mini_h, feat_b, t->feat_w, t->feat_h, p->dx1, p->dy1)
                : eval_cov_fixed_q8(t, feat_a, feat_b, p->dx1, p->dy1, false);
            if (inv_sc_q8 != 256) v1 = tog_sym_round_rshift(v1 * inv_sc_q8, 8);
            t->csbc_obs_buf[t->csbc_scan_idx] = (int32_t)v1;
            if ((int32_t)v1 > t->csbc_scan_max_raw) t->csbc_scan_max_raw = (int32_t)v1;
            t->csbc_scan_idx++;
            t->csbc_scan_sub_idx = 0;
            t->frame_csbc_scan_evals++;
            rem--;
        } else {
            if (t->csbc_scan_sub_idx == 0) {
                int64_t v1 = use_mini_anchor
                    ? eval_cov_mini_anchor_q8(t, feat_a, t->anchor_mini_x0, t->anchor_mini_y0, t->anchor_mini_w, t->anchor_mini_h, feat_b, t->feat_w, t->feat_h, p->dx1, p->dy1)
                    : eval_cov_fixed_q8(t, feat_a, feat_b, p->dx1, p->dy1, false);
                if (inv_sc_q8 != 256) v1 = tog_sym_round_rshift(v1 * inv_sc_q8, 8);
                t->csbc_scan_pair_tmp = (int32_t)v1;
                if ((int32_t)v1 > t->csbc_scan_max_raw) t->csbc_scan_max_raw = (int32_t)v1;
                t->csbc_scan_sub_idx = 1;
                t->frame_csbc_scan_evals++;
                rem--;
                if (rem <= 0) break;
            }
            int64_t v2 = use_mini_anchor
                ? eval_cov_mini_anchor_q8(t, feat_a, t->anchor_mini_x0, t->anchor_mini_y0, t->anchor_mini_w, t->anchor_mini_h, feat_b, t->feat_w, t->feat_h, p->dx2, p->dy2)
                : eval_cov_fixed_q8(t, feat_a, feat_b, p->dx2, p->dy2, false);
            if (inv_sc_q8 != 256) v2 = tog_sym_round_rshift(v2 * inv_sc_q8, 8);
            int32_t v1 = t->csbc_scan_pair_tmp;
            if ((int32_t)v2 > t->csbc_scan_max_raw) t->csbc_scan_max_raw = (int32_t)v2;
            int32_t asym = i32_abs(v1 - (int32_t)v2);
            if (asym > t->csbc_scan_max_asym) t->csbc_scan_max_asym = asym;
            t->csbc_obs_buf[t->csbc_scan_idx] = (int32_t)tog_sym_round_rshift((int64_t)v1 + v2, 1);
            t->csbc_scan_idx++;
            t->csbc_scan_sub_idx = 0;
            t->frame_csbc_scan_evals++;
            rem--;
        }
    }

    if (t->csbc_scan_idx < t->num_sym_pairs) {
        return false;
    }

    int32_t origin_val = t->csbc_obs_buf[t->num_sym_pairs - 1];
    int32_t asym_lim   = use_mini_anchor ? origin_val : (origin_val >> 1);
    *out_clean_peak_sym = (origin_val > 0) &&
                          (origin_val >= t->csbc_scan_max_raw) &&
                          (t->csbc_scan_max_asym < asym_lim);
    unpack_sym_buf_to_grid(t, out_obs_grid);
    reset_csbc_scan_state(t);
    return true;
}

static void compute_sym_csbc_obs_burst(
    TogTracker *t, const int16_t *feat_a, const int16_t *feat_b,
    int32_t bg_a, int32_t bg_b, bool use_mini_anchor,
    int32_t *out_obs_grid, bool *out_clean_peak_sym)
{
    const int32_t L = t->csbc_max_lag;
    const int32_t side = 2 * L + 1;
    int32_t raw_obs[TOG_MAX_CSBC_GRID];

    int32_t max_raw = -(1 << 30);
    for (int32_t dy = -L; dy <= L; ++dy) {
        for (int32_t dx = -L; dx <= L; ++dx) {
            int32_t v = use_mini_anchor
                ? (int32_t)eval_cov_mini_anchor_q8(t, feat_a, t->anchor_mini_x0, t->anchor_mini_y0, t->anchor_mini_w, t->anchor_mini_h, feat_b, t->feat_w, t->feat_h, dx, dy)
                : (int32_t)eval_cov_fixed_q8(t, feat_a, feat_b, dx, dy, false);
            raw_obs[(dy + L) * side + (dx + L)] = v;
            if (v > max_raw) max_raw = v;
        }
    }

    int32_t origin_val = raw_obs[L * side + L];
    int32_t max_asym = 0;
    const int32_t total = side * side;
    for (int32_t i = 0; i < total; ++i) {
        int32_t a = i32_abs(raw_obs[i] - raw_obs[total - 1 - i]);
        if (a > max_asym) max_asym = a;
    }
    int32_t asym_lim = use_mini_anchor ? origin_val : (origin_val >> 1);
    *out_clean_peak_sym = (origin_val > 0) && (origin_val >= max_raw) && (max_asym < asym_lim);

    int32_t inv_sc_q8 = compute_ae_inv_scale_q8(t, bg_a, bg_b, 0);
    for (int32_t i = 0; i < total; ++i) {
        int64_t sym_v = tog_sym_round_rshift((int64_t)raw_obs[i] + raw_obs[total - 1 - i], 1);
        if (inv_sc_q8 != 256) {
            sym_v = tog_sym_round_rshift(sym_v * inv_sc_q8, 8);
        }
        out_obs_grid[i] = (int32_t)sym_v;
    }
}

static void refresh_csbc_anchor(TogTracker *t, const int16_t *cur_feat, int32_t frame_idx, int32_t cur_var_q8, bool has_cur_var) {
    if (t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_MINI_ANCHOR_COLD) {
        const int32_t fw = t->feat_w;
        const int32_t fh = t->feat_h;
        const int32_t mw = (fw + 1) >> 1;
        const int32_t mh = (fh + 1) >> 1;
        const int32_t x0 = (fw - mw) >> 1;
        const int32_t y0 = (fh - mh) >> 1;
        for (int32_t r = 0; r < mh; ++r) {
            memcpy(t->anchor_feat + r * mw, cur_feat + (y0 + r) * fw + x0, (size_t)mw * sizeof(int16_t));
        }
        t->anchor_mini_w  = mw;
        t->anchor_mini_h  = mh;
        t->anchor_mini_x0 = x0;
        t->anchor_mini_y0 = y0;
        t->anchor_var_q8 = has_cur_var
                         ? cur_var_q8
                         : (int32_t)eval_cov_mini_anchor_q8(t, t->anchor_feat, x0, y0, mw, mh, cur_feat, fw, fh, 0, 0);
    } else {
        const size_t nbytes = (size_t)(t->feat_w * t->feat_h) * sizeof(int16_t);
        memcpy(t->anchor_feat, cur_feat, nbytes);
        t->anchor_mini_w  = t->feat_w;
        t->anchor_mini_h  = t->feat_h;
        t->anchor_mini_x0 = 0;
        t->anchor_mini_y0 = 0;
        t->anchor_var_q8 = has_cur_var
                         ? cur_var_q8
                         : (int32_t)eval_cov_fixed_q8(t, cur_feat, cur_feat, 0, 0, false);
    }
    t->has_anchor   = true;
    t->anchor_bg    = t->cur_bg_level;
    t->anchor_frame = frame_idx;
    t->anchor_dx_q8 = 0;
    t->anchor_dy_q8 = 0;
    reset_csbc_scan_state(t);
}

static bool step_zero_anchor_init_calib(TogTracker *t, int32_t frame_idx, int32_t cur_raw_var_q8) {
    const int32_t L = t->csbc_max_lag;
    const int32_t side = 2 * L + 1;
    const int32_t total = side * side;
    t->csbc_state = TOG_CSBC_STATE_INIT_CALIB;
    t->cold_blind_frames++;

    if ((frame_idx - t->ref_idx) < 15) return false;

    int32_t obs[TOG_MAX_CSBC_GRID];
    bool is_clean_peak_sym = false;
    const int64_t decorr_num = 192;

    if (t->cfg.csbc_scan_lags_per_frame > 0) {
        int32_t budget = i32_min(14, i32_max(t->cfg.csbc_scan_lags_per_frame, 14));
        if (!t->csbc_scan_active) {
            int32_t obs00 = (int32_t)eval_cov_fixed_q8(t, t->ref_feat, t->cur_feat, 0, 0, false);
            t->frame_csbc_scan_evals++;
            int32_t min_var = i32_min(t->init_calib_ref_var_q8, cur_raw_var_q8);
            if (obs00 <= 0 || obs00 >= (int32_t)tog_sym_round_rshift((int64_t)min_var * decorr_num, 8)) {
                return false;
            }
            budget = i32_max(1, budget - 1);
        }
        int32_t ref_cal = (t->bg_cal_level > 0) ? t->bg_cal_level : t->ref_bg_level;
        if (!advance_sym_csbc_scan(t, t->ref_feat, t->cur_feat, t->ref_bg_level, t->cur_bg_level,
                                   budget, ref_cal, false, obs, &is_clean_peak_sym)) {
            return false;
        }
    } else {
        int32_t obs00 = (int32_t)eval_cov_fixed_q8(t, t->ref_feat, t->cur_feat, 0, 0, false);
        t->frame_csbc_scan_evals++;
        int32_t min_var = i32_min(t->init_calib_ref_var_q8, cur_raw_var_q8);
        if (obs00 <= 0 || obs00 >= (int32_t)tog_sym_round_rshift((int64_t)min_var * decorr_num, 8)) {
            return false;
        }
        compute_sym_csbc_obs_burst(t, t->ref_feat, t->cur_feat, t->ref_bg_level, t->cur_bg_level,
                                   false, obs, &is_clean_peak_sym);
        t->frame_csbc_scan_evals += total;
    }

    if (!is_clean_peak_sym) return false;

    if (t->csbc_updates == 0) {
        if (t->cfg.ae_scalar_mode == TOG_AE_SCALAR_RAW_SUM && t->bg_cal_level <= 0 && t->ref_bg_level > 0) {
            t->bg_cal_level = t->ref_bg_level;
            if (t->cfg.csbc_scan_lags_per_frame == 0 && t->cur_bg_level > 0) {
                int32_t inv_sc_q8 = compute_ae_inv_scale_q8(t, t->ref_bg_level, t->cur_bg_level, 0);
                if (inv_sc_q8 != 256) {
                    for (int32_t i = 0; i < total; ++i) {
                        obs[i] = (int32_t)tog_sym_round_rshift((int64_t)obs[i] * inv_sc_q8, 8);
                    }
                }
            }
        }
        memcpy(t->bs_table_q8, obs, sizeof(int32_t) * (size_t)total);
        check_bs_s24_overflow(t);
        t->base_bs00_q8 = i32_max(1, t->bs_table_q8[L * side + L]);
        update_csbc_thresholds(t, t->base_bs00_q8);
        t->csbc_updates++;
    } else {
        int32_t obs00_sym = obs[L * side + L];
        if (obs00_sym > 0 && obs00_sym <= (int32_t)(((int64_t)t->base_bs00_q8 * 3) >> 1)) {
            for (int32_t i = 0; i < total; ++i) {
                t->bs_table_q8[i] += (int32_t)tog_sym_round_rshift((int64_t)obs[i] - t->bs_table_q8[i], 1);
            }
            check_bs_s24_overflow(t);
            t->base_bs00_q8 = i32_max(1, t->bs_table_q8[L * side + L]);
            update_csbc_thresholds(t, t->base_bs00_q8);
            t->csbc_updates++;
        } else {
            t->csbc_rejected++;
        }
    }

    memcpy(t->ref_feat, t->cur_feat, (size_t)(t->feat_w * t->feat_h) * sizeof(int16_t));
    t->ref_idx               = frame_idx;
    t->ref_bg_level          = t->cur_bg_level;
    t->init_calib_ref_var_q8 = cur_raw_var_q8;
    t->last_dx_q8            = 0;
    t->last_dy_q8            = 0;
    t->vx_q8                 = 0;
    t->vy_q8                 = 0;

    if (t->csbc_updates >= t->cfg.zero_anchor_init_samples) {
        t->bs_valid   = true;
        t->csbc_state = TOG_CSBC_STATE_TL_ADAPT;
        if (t->csbc_warmup_done_frame < 0) t->csbc_warmup_done_frame = frame_idx;
        return true;
    }
    return false;
}

static void update_zero_anchor_tl_adapt(
    TogTracker *t, int32_t frame_idx, bool raw_energy_ok,
    const int16_t *tl_ref_feat, int32_t tl_ref_bg, int32_t tl_ref_idx,
    int32_t max_scan_budget)
{
    if (!t->bs_valid || !t->has_bs_table || !tl_ref_feat) return;
    if (tl_ref_idx == frame_idx) return;
    if (raw_energy_ok || (i32_abs(t->vx_q8) + i32_abs(t->vy_q8) == 0)) return;

    const int32_t L = t->csbc_max_lag;
    const int32_t side = 2 * L + 1;
    const int32_t total = side * side;
    t->csbc_state = TOG_CSBC_STATE_TL_ADAPT;

    int32_t obs[TOG_MAX_CSBC_GRID];
    bool is_clean_peak_sym = false;

    if (t->cfg.csbc_scan_lags_per_frame > 0) {
        int32_t budget = i32_min(t->cfg.csbc_scan_lags_per_frame, i32_max(0, max_scan_budget));
        if (!advance_sym_csbc_scan(t, tl_ref_feat, t->cur_feat, tl_ref_bg, t->cur_bg_level,
                                   budget, 0, false, obs, &is_clean_peak_sym)) {
            return;
        }
    } else {
        compute_sym_csbc_obs_burst(t, tl_ref_feat, t->cur_feat, tl_ref_bg, t->cur_bg_level,
                                   false, obs, &is_clean_peak_sym);
        t->frame_csbc_scan_evals += total;
    }

    int32_t obs00 = obs[L * side + L];
    int32_t b00 = i32_max(1, t->bs_table_q8[L * side + L]);
    bool fast_mode = (t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_LIFECYCLE_0A && t->bs_fast_adapt_rem > 0);
    bool lo_ok = fast_mode ? (obs00 >= (b00 >> 2)) : (obs00 >= (b00 >> 1));
    bool hi_ok = fast_mode ? (obs00 <= (int32_t)(((int64_t)b00 * 5) >> 1)) : (obs00 <= (int32_t)(((int64_t)b00 * 3) >> 1));
    if (!is_clean_peak_sym || !lo_ok || !hi_ok) {
        t->csbc_rejected++;
        t->tl_csbc_rejected++;
    } else {
        int32_t lim = fast_mode ? i32_max(512, b00) : i32_max(256, b00 >> 3);
        int32_t sh  = fast_mode ? 1 : t->cfg.csbc_adapt_shift;
        for (int32_t i = 0; i < total; ++i) {
            int32_t diff = i32_clamp(obs[i] - t->bs_table_q8[i], -lim, lim);
            t->bs_table_q8[i] += (int32_t)tog_sym_round_rshift(diff, sh);
        }
        check_bs_s24_overflow(t);
        t->base_bs00_q8 = i32_max(1, t->bs_table_q8[L * side + L]);
        if (t->cfg.ae_scalar_mode == TOG_AE_SCALAR_NONE) {
            update_csbc_thresholds(t, t->base_bs00_q8);
        }
        t->csbc_updates++;
        t->tl_csbc_updates++;
        if (fast_mode) {
            t->bs_fast_adapt_rem = i32_max(0, t->bs_fast_adapt_rem - 1);
        }
    }
}

static bool update_online_csbc_fsm(
    TogTracker *t, int32_t frame_idx, int32_t fdx_q8, int32_t fdy_q8, bool is_coasting,
    bool raw_energy_ok, const int16_t *tl_ref_feat, int32_t tl_ref_bg, int32_t tl_ref_idx,
    int32_t cur_raw_var_q8, int32_t max_scan_budget)
{
    if (t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_OFF || !t->has_bs_table) return false;
    if (t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_ZERO_ANCHOR_COLD ||
        t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_LIFECYCLE_0A) {
        update_zero_anchor_tl_adapt(t, frame_idx, raw_energy_ok, tl_ref_feat, tl_ref_bg, tl_ref_idx, max_scan_budget);
        return false;
    }

    const bool is_mini = (t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_MINI_ANCHOR_COLD);
    const int32_t eff_cur_var_q8 = is_mini
        ? (int32_t)eval_cov_mini_anchor_self_q8(t, t->cur_feat, t->feat_w, t->feat_h)
        : cur_raw_var_q8;
    const bool robust_cold = t->cfg.csbc_cold_robust;
    int64_t decorr_num = 192;
    if (robust_cold && t->csbc_updates == 0) {
        int32_t gap = frame_idx - t->anchor_frame;
        if (t->cfg.col_row_demean) {
            /*
             * 89% 1D FPN already stripped on Frame 0 => fast first-circle warmup without poison risk.
             * Cap decorr_num at 220/256 (0.859), safely below stationary temporal-noise floor (~0.894-0.921)
             * so a stationary mouse on textureless glass never falsely triggers CSBC cold-start!
             */
            if (gap < 30)      decorr_num = 176; /* 0.688 */
            else               decorr_num = 220; /* 0.859: unlocks wiped glass (<=0.844) yet blocks still noise (>=0.894) */
        } else {
            if (gap < 160)      decorr_num = 128; /* 0.50: prevent premature 5ms poison table */
            else if (gap < 240) decorr_num = 192; /* 0.75: standard decorrelation */
            else                decorr_num = 244; /* 0.953: unlock ultra-high-FPN clean glass */
        }
    }
    const int32_t L = t->csbc_max_lag;
    const int32_t side = 2 * L + 1;
    const int32_t total = side * side;
    int32_t obs[TOG_MAX_CSBC_GRID];
    bool is_clean_peak_sym = false;

    if ((t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_COLD || is_mini) &&
        t->csbc_updates < t->cfg.csbc_warmup_min) {
        t->csbc_state = TOG_CSBC_STATE_COLD_WARMUP;
        if (t->csbc_updates == 0) {
            int32_t min_init_gap = t->cfg.col_row_demean ? 18 : (robust_cold ? 60 : 15);
            if ((frame_idx - t->anchor_frame) < min_init_gap) return false;

            int32_t init_obs00 = 0;
            int32_t init_min_var = 0;
            if (t->cfg.csbc_scan_lags_per_frame > 0) {
                int32_t budget = i32_min(14, i32_max(t->cfg.csbc_scan_lags_per_frame, max_scan_budget));
                if (!t->csbc_scan_active) {
                    if (budget <= 0) return false;
                    int32_t obs00 = is_mini
                        ? (int32_t)eval_cov_mini_anchor_q8(t, t->anchor_feat, t->anchor_mini_x0, t->anchor_mini_y0, t->anchor_mini_w, t->anchor_mini_h, t->cur_feat, t->feat_w, t->feat_h, 0, 0)
                        : (int32_t)eval_cov_fixed_q8(t, t->anchor_feat, t->cur_feat, 0, 0, false);
                    t->frame_csbc_scan_evals++;
                    int32_t min_var = i32_min(t->anchor_var_q8, eff_cur_var_q8);
                    init_obs00 = obs00;
                    init_min_var = min_var;
                    if (obs00 <= 0 || obs00 >= (int32_t)tog_sym_round_rshift((int64_t)min_var * decorr_num, 8)) {
                        return false;
                    }
                    budget--;
                }
                int32_t ref_cal = (t->bg_cal_level > 0) ? t->bg_cal_level : t->anchor_bg;
                if (!advance_sym_csbc_scan(t, t->anchor_feat, t->cur_feat, t->anchor_bg, t->cur_bg_level,
                                           budget, ref_cal, is_mini, obs, &is_clean_peak_sym)) {
                    return false;
                }
            } else {
                int32_t obs00 = is_mini
                    ? (int32_t)eval_cov_mini_anchor_q8(t, t->anchor_feat, t->anchor_mini_x0, t->anchor_mini_y0, t->anchor_mini_w, t->anchor_mini_h, t->cur_feat, t->feat_w, t->feat_h, 0, 0)
                    : (int32_t)eval_cov_fixed_q8(t, t->anchor_feat, t->cur_feat, 0, 0, false);
                t->frame_csbc_scan_evals++;
                int32_t min_var = i32_min(t->anchor_var_q8, eff_cur_var_q8);
                init_obs00 = obs00;
                init_min_var = min_var;
                if (obs00 <= 0 || obs00 >= (int32_t)tog_sym_round_rshift((int64_t)min_var * decorr_num, 8)) {
                    return false;
                }
                compute_sym_csbc_obs_burst(t, t->anchor_feat, t->cur_feat, t->anchor_bg, t->cur_bg_level,
                                           is_mini, obs, &is_clean_peak_sym);
                t->frame_csbc_scan_evals += total;
            }

            if (!is_clean_peak_sym) {
                /*
                 * Anti-deadlock guard (CsbcColdRobust=1): on high-dust glass (e.g. 10MHz Leo
                 * where dust energy >> FPN), strong dust sidelobes can break center symmetry.
                 * If we already waited >=120 frames and obs00 is well decorrelated (<25% var),
                 * unlock with a conservative zero/low-bias initial table so tracking starts!
                 */
                int32_t obs00_sym = obs[L * side + L];
                int32_t ref_var = (init_min_var > 0) ? init_min_var : i32_min(t->anchor_var_q8, eff_cur_var_q8);
                if (robust_cold && (frame_idx - t->anchor_frame) >= 120 &&
                    obs00_sym > 0 && obs00_sym < (ref_var >> 2)) {
                    memset(obs, 0, sizeof(int32_t) * (size_t)total);
                    obs[L * side + L] = obs00_sym;
                    (void)init_obs00;
                } else {
                    return false;
                }
            }

            if (t->cfg.ae_scalar_mode == TOG_AE_SCALAR_RAW_SUM && t->bg_cal_level <= 0 && t->anchor_bg > 0) {
                t->bg_cal_level = t->anchor_bg;
                if (t->cfg.csbc_scan_lags_per_frame == 0 && t->cur_bg_level > 0) {
                    int32_t inv_sc_q8 = compute_ae_inv_scale_q8(t, t->anchor_bg, t->cur_bg_level, 0);
                    if (inv_sc_q8 != 256) {
                        for (int32_t i = 0; i < total; ++i) {
                            obs[i] = (int32_t)tog_sym_round_rshift((int64_t)obs[i] * inv_sc_q8, 8);
                        }
                    }
                }
            }

            memcpy(t->bs_table_q8, obs, sizeof(int32_t) * (size_t)total);
            check_bs_s24_overflow(t);
            t->base_bs00_q8 = i32_max(1, t->bs_table_q8[L * side + L]);
            update_csbc_thresholds(t, t->base_bs00_q8);
            memcpy(t->ref_feat, t->cur_feat, (size_t)(t->feat_w * t->feat_h) * sizeof(int16_t));
            t->ref_idx      = frame_idx;
            t->ref_bg_level = t->cur_bg_level;
            t->last_dx_q8   = 0;
            t->last_dy_q8   = 0;
            t->csbc_updates++;
            refresh_csbc_anchor(t, t->cur_feat, frame_idx, eff_cur_var_q8, true);
            return true;
        }

        if (is_coasting) return false;
        const int64_t warmup_d2_q16 = ((int64_t)(16 * 256)) * ((int64_t)(16 * 256));
        if (t->cfg.csbc_scan_lags_per_frame > 0) {
            if (!t->csbc_scan_active) {
                t->anchor_dx_q8 += fdx_q8;
                t->anchor_dy_q8 += fdy_q8;
                int64_t d2 = (int64_t)t->anchor_dx_q8 * t->anchor_dx_q8 + (int64_t)t->anchor_dy_q8 * t->anchor_dy_q8;
                if (d2 < warmup_d2_q16) return false;
            }
            int32_t budget = i32_min(t->cfg.csbc_scan_lags_per_frame, i32_max(0, max_scan_budget));
            if (!advance_sym_csbc_scan(t, t->anchor_feat, t->cur_feat, t->anchor_bg, t->cur_bg_level,
                                       budget, 0, is_mini, obs, &is_clean_peak_sym)) {
                return false;
            }
        } else {
            t->anchor_dx_q8 += fdx_q8;
            t->anchor_dy_q8 += fdy_q8;
            int64_t d2 = (int64_t)t->anchor_dx_q8 * t->anchor_dx_q8 + (int64_t)t->anchor_dy_q8 * t->anchor_dy_q8;
            if (d2 < warmup_d2_q16) return false;
            compute_sym_csbc_obs_burst(t, t->anchor_feat, t->cur_feat, t->anchor_bg, t->cur_bg_level,
                                       is_mini, obs, &is_clean_peak_sym);
            t->frame_csbc_scan_evals += total;
        }

        int32_t obs00_sym = obs[L * side + L];
        if (is_clean_peak_sym && obs00_sym > 0 && obs00_sym <= (int32_t)(((int64_t)t->base_bs00_q8 * 3) >> 1)) {
            int sh = (t->csbc_updates == 1) ? 1 : ((t->csbc_updates < 4) ? 2 : 3);
            /* Anti-poison downward floor: if a cleaner decorrelated sample is much lower, snap down fast! */
            if (robust_cold && obs00_sym < (t->base_bs00_q8 * 3) / 4) {
                sh = (obs00_sym < (t->base_bs00_q8 >> 1)) ? 0 : 1;
            }
            for (int32_t i = 0; i < total; ++i) {
                t->bs_table_q8[i] += (int32_t)tog_sym_round_rshift((int64_t)obs[i] - t->bs_table_q8[i], sh);
            }
            check_bs_s24_overflow(t);
            t->base_bs00_q8 = i32_max(1, t->bs_table_q8[L * side + L]);
            update_csbc_thresholds(t, t->base_bs00_q8);
            t->csbc_updates++;
        } else {
            t->csbc_rejected++;
        }

        refresh_csbc_anchor(t, t->cur_feat, frame_idx, eff_cur_var_q8, true);
        if (t->csbc_updates >= t->cfg.csbc_warmup_min) {
            t->csbc_state = TOG_CSBC_STATE_ADAPT;
            if (t->csbc_warmup_done_frame < 0) t->csbc_warmup_done_frame = frame_idx;
        }
        return false;
    }

    /* ADAPT / FROZEN steady-state branch */
    if (is_coasting) {
        t->csbc_state = TOG_CSBC_STATE_FROZEN;
        return false;
    }

    if (t->cfg.csbc_scan_lags_per_frame > 0) {
        if (!t->csbc_scan_active) {
            t->anchor_dx_q8 += fdx_q8;
            t->anchor_dy_q8 += fdy_q8;
            int64_t d2 = (int64_t)t->anchor_dx_q8 * t->anchor_dx_q8 + (int64_t)t->anchor_dy_q8 * t->anchor_dy_q8;
            if (d2 < t->csbc_decorr_d2_q16) {
                t->csbc_state = TOG_CSBC_STATE_FROZEN;
                return false;
            }
        }
        t->csbc_state = TOG_CSBC_STATE_ADAPT;
        int32_t budget = i32_min(t->cfg.csbc_scan_lags_per_frame, i32_max(0, max_scan_budget));
        if (!advance_sym_csbc_scan(t, t->anchor_feat, t->cur_feat, t->anchor_bg, t->cur_bg_level,
                                   budget, 0, is_mini, obs, &is_clean_peak_sym)) {
            return false;
        }
    } else {
        t->anchor_dx_q8 += fdx_q8;
        t->anchor_dy_q8 += fdy_q8;
        int64_t d2 = (int64_t)t->anchor_dx_q8 * t->anchor_dx_q8 + (int64_t)t->anchor_dy_q8 * t->anchor_dy_q8;
        if (d2 < t->csbc_decorr_d2_q16) {
            t->csbc_state = TOG_CSBC_STATE_FROZEN;
            return false;
        }
        t->csbc_state = TOG_CSBC_STATE_ADAPT;
        compute_sym_csbc_obs_burst(t, t->anchor_feat, t->cur_feat, t->anchor_bg, t->cur_bg_level,
                                   is_mini, obs, &is_clean_peak_sym);
        t->frame_csbc_scan_evals += total;
    }

    int32_t obs00 = obs[L * side + L];
    int32_t b00 = i32_max(1, t->bs_table_q8[L * side + L]);
    bool allow_down_heal = robust_cold && is_clean_peak_sym && (obs00 > 0) && (obs00 < (b00 >> 1));
    if (!is_clean_peak_sym || (!allow_down_heal && obs00 < (b00 >> 1)) || obs00 > (int32_t)(((int64_t)b00 * 3) >> 1)) {
        t->csbc_rejected++;
    } else if (allow_down_heal) {
        /* Anti-poison steady-state recovery: pull overestimated B_S down toward true static FPN floor */
        for (int32_t i = 0; i < total; ++i) {
            t->bs_table_q8[i] += (int32_t)tog_sym_round_rshift((int64_t)obs[i] - t->bs_table_q8[i], 1);
        }
        check_bs_s24_overflow(t);
        t->base_bs00_q8 = i32_max(1, t->bs_table_q8[L * side + L]);
        update_csbc_thresholds(t, t->base_bs00_q8);
        t->csbc_updates++;
    } else {
        int32_t lim = i32_max(256, b00 >> 3);
        for (int32_t i = 0; i < total; ++i) {
            int32_t diff = i32_clamp(obs[i] - t->bs_table_q8[i], -lim, lim);
            t->bs_table_q8[i] += (int32_t)tog_sym_round_rshift(diff, t->cfg.csbc_adapt_shift);
        }
        check_bs_s24_overflow(t);
        t->base_bs00_q8 = i32_max(1, t->bs_table_q8[L * side + L]);
        if (t->cfg.ae_scalar_mode == TOG_AE_SCALAR_NONE) {
            update_csbc_thresholds(t, t->base_bs00_q8);
        }
        t->csbc_updates++;
    }

    refresh_csbc_anchor(t, t->cur_feat, frame_idx, eff_cur_var_q8, true);
    return false;
}

static bool update_auto_surface_fsm(
    TogTracker *t, const int16_t *raw_ptr, int roi_w, int roi_h, int raw_stride,
    int32_t frame_idx, int32_t cur_raw_var_q8)
{
    if (t->cfg.surface_mode != TOG_SURFACE_AUTO) return false;

    const int32_t fw = t->feat_w;
    const int32_t fh = t->feat_h;

    if (t->active_surface == TOG_SURFACE_GLASS) {
        int32_t act_th, var_th, quad_th;
        if (t->feat_bits == 8) {
            act_th  = 16;
            var_th  = t->cfg.desk_enter_var_q8;
            quad_th = t->cfg.desk_enter_min_quad_act;
        } else {
            int32_t base_sh8 = 5;
            switch (t->active_filter) {
            case TOG_FILTER_BANDPASS3X7_R0: base_sh8 = 4; break;
            case TOG_FILTER_BOX2_LAP4:      base_sh8 = 1; break;
            case TOG_FILTER_BOX2_LAP8:      base_sh8 = 2; break;
            case TOG_FILTER_DOG5X5_ZN:      base_sh8 = 2; break;
            case TOG_FILTER_WIDE_DOG5X5:    base_sh8 = 3; break;
            case TOG_FILTER_BOX2_SADDLE3:   base_sh8 = 1; break;
            case TOG_FILTER_OPTNAVI_CTRL:   base_sh8 = 2; break;
            case TOG_FILTER_BANDPASS3X7:
            default:                        base_sh8 = 5; break;
            }
            int32_t delta_sh = i32_max(0, t->feat_shift - base_sh8);
            act_th  = i32_max(1, 16 >> delta_sh);
            var_th  = i32_max(256, t->cfg.desk_enter_var_q8 >> (2 * delta_sh + 1));
            quad_th = t->cfg.desk_enter_min_quad_act;
        }
        const int32_t hy = fh / 2;
        const int32_t hx = fw / 2;
        int32_t q0 = 0, q1 = 0, q2 = 0, q3 = 0;
        for (int32_t y = 0; y < fh; ++y) {
            const int16_t *row = t->cur_feat + y * fw;
            for (int32_t x = 0; x < fw; ++x) {
                if (i32_abs(row[x]) >= act_th) {
                    if (y < hy) {
                        if (x < hx) q0++; else q1++;
                    } else {
                        if (x < hx) q2++; else q3++;
                    }
                }
            }
        }
        int32_t min_q = i32_min(i32_min(q0, q1), i32_min(q2, q3));
        bool want_desk = (cur_raw_var_q8 > var_th) && (min_q >= quad_th);
        if (want_desk) t->surface_debounce_cnt++;
        else           t->surface_debounce_cnt = 0;

        if (t->surface_debounce_cnt >= t->cfg.surface_debounce) {
            apply_surface_profile(t, TOG_SURFACE_DESK);
            int32_t nfw = 0, nfh = 0;
            preprocess_frame(t, raw_ptr, roi_w, roi_h, raw_stride, t->ref_feat, &nfw, &nfh, NULL);
            t->feat_w               = nfw;
            t->feat_h               = nfh;
            t->has_ref              = true;
            t->ref_idx              = frame_idx;
            t->ref_bg_level         = t->cur_bg_level;
            t->last_dx_q8           = 0;
            t->last_dy_q8           = 0;
            t->consec_coast         = 0;
            t->surface_debounce_cnt = 0;
            t->surface_switches++;
            t->keyframe_updates++;
            return true;
        }
    } else {
        int64_t cor_e = 0;
        const int32_t n = fw * fh;
        for (int32_t i = 0; i < n; ++i) {
            int32_t v = t->cur_feat[i];
            cor_e += (int64_t)(v * v);
        }
        bool want_glass = (cor_e < t->cfg.glass_enter_core_e);
        if (want_glass) t->surface_debounce_cnt++;
        else            t->surface_debounce_cnt = 0;

        if (t->surface_debounce_cnt >= t->cfg.surface_debounce) {
            apply_surface_profile(t, TOG_SURFACE_GLASS);
            int32_t nfw = 0, nfh = 0;
            preprocess_frame(t, raw_ptr, roi_w, roi_h, raw_stride, t->ref_feat, &nfw, &nfh, NULL);
            t->feat_w               = nfw;
            t->feat_h               = nfh;
            t->has_ref              = true;
            t->ref_idx              = frame_idx;
            t->ref_bg_level         = t->cur_bg_level;
            t->last_dx_q8           = 0;
            t->last_dy_q8           = 0;
            t->consec_coast         = 0;
            t->surface_debounce_cnt = 0;
            t->surface_switches++;
            t->keyframe_updates++;
            if (t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_ZERO_ANCHOR_COLD ||
                t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_LIFECYCLE_0A) {
                if (!t->bs_valid) {
                    t->init_calib_ref_var_q8 = (int32_t)eval_cov_fixed_q8(t, t->ref_feat, t->ref_feat, 0, 0, false);
                    t->csbc_state = TOG_CSBC_STATE_INIT_CALIB;
                } else {
                    t->csbc_state = TOG_CSBC_STATE_TL_ADAPT;
                }
            } else if (t->cfg.online_csbc_mode != TOG_ONLINE_CSBC_OFF) {
                refresh_csbc_anchor(t, t->ref_feat, frame_idx, 0, false);
            }
            return true;
        }
    }
    return false;
}

void tog_tracker_init(
    TogTracker *t, const TogConfig *cfg,
    const int32_t *opt_bs_table_q8, int32_t opt_bg_cal_level)
{
    memset(t, 0, sizeof(*t));
    if (cfg) t->cfg = *cfg;
    else     tog_config_set_defaults(&t->cfg);

    /* subpixel_scale=32 => subpel_bit=5 */
    int sb = 4;
    int sc = t->cfg.subpixel_scale;
    while ((1 << sb) < sc && sb < 8) sb++;
    t->subpel_bit = sb;

    t->active_filter    = t->cfg.filter_type;
    t->feat_bits        = t->cfg.feature_bits;
    t->feat_shift       = t->cfg.feature_shift;
    t->glass_filter_type = (t->cfg.filter_type == TOG_FILTER_CORNER3X3)
                         ? TOG_FILTER_BANDPASS3X7 : t->cfg.filter_type;
    t->glass_feat_bits   = (t->cfg.filter_type == TOG_FILTER_CORNER3X3) ? 8 : t->cfg.feature_bits;
    t->glass_feat_shift  = (t->cfg.filter_type == TOG_FILTER_CORNER3X3) ? 5 : t->cfg.feature_shift;

    t->csbc_decorr_d2_q16 = (int64_t)t->cfg.csbc_decorr_px_q8 * t->cfg.csbc_decorr_px_q8;
    t->csbc_warmup_done_frame = -1;
    t->ref_idx = -1;
    t->frame_ae_scale_q8 = 256;
    t->ae_scale_min_q8   = 256;
    t->ae_scale_max_q8   = 256;

    const int32_t L = i32_clamp(t->cfg.csbc_max_lag, 0, TOG_MAX_CSBC_LAG);
    const int32_t side = 2 * L + 1;
    const int32_t total = side * side;

    if ((t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_ZERO_ANCHOR_COLD ||
         t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_LIFECYCLE_0A) && t->cfg.fpn_mode == TOG_FPN_CSBC) {
        t->has_bs_table = true;
        t->csbc_max_lag = L;
        t->base_bs00_q8 = 0;
        t->csbc_bs00_q8 = 1;
        t->csbc_state   = TOG_CSBC_STATE_INIT_CALIB;
        t->bs_valid     = false;
    } else if ((t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_COLD ||
                t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_MINI_ANCHOR_COLD) &&
               opt_bs_table_q8 == NULL && t->cfg.fpn_mode == TOG_FPN_CSBC) {
        t->has_bs_table = true;
        t->csbc_max_lag = L;
        t->base_bs00_q8 = 0;
        t->csbc_bs00_q8 = 1;
        t->csbc_state   = TOG_CSBC_STATE_COLD_WARMUP;
        t->bs_valid     = false;
    } else if (opt_bs_table_q8 != NULL && t->cfg.fpn_mode == TOG_FPN_CSBC) {
        t->has_bs_table = true;
        t->csbc_max_lag = L;
        memcpy(t->bs_table_q8, opt_bs_table_q8, sizeof(int32_t) * (size_t)total);
        t->base_bs00_q8 = i32_max(1, t->bs_table_q8[L * side + L]);
        t->csbc_bs00_q8 = t->base_bs00_q8;
        t->bs_valid     = true;
        if (t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_ADAPT)     t->csbc_state = TOG_CSBC_STATE_ADAPT;
        else if (t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_COLD ||
                 t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_MINI_ANCHOR_COLD) t->csbc_state = TOG_CSBC_STATE_COLD_WARMUP;
        else                                                      t->csbc_state = TOG_CSBC_STATE_OFF;
    } else {
        t->has_bs_table = false;
        t->csbc_max_lag = 0;
        t->base_bs00_q8 = 0;
        t->csbc_bs00_q8 = 0;
        t->csbc_state   = TOG_CSBC_STATE_OFF;
        if (t->cfg.online_csbc_mode != TOG_ONLINE_CSBC_COLD &&
            t->cfg.online_csbc_mode != TOG_ONLINE_CSBC_MINI_ANCHOR_COLD &&
            t->cfg.online_csbc_mode != TOG_ONLINE_CSBC_ZERO_ANCHOR_COLD &&
            t->cfg.online_csbc_mode != TOG_ONLINE_CSBC_LIFECYCLE_0A) {
            t->cfg.online_csbc_mode = TOG_ONLINE_CSBC_OFF;
        }
    }

    t->has_glass_bs_table = t->has_bs_table;
    t->bg_cal_level = (opt_bg_cal_level > 0) ? opt_bg_cal_level : 0;

    build_sym_lag_pairs(t, t->csbc_max_lag);
    reset_csbc_scan_state(t);
    update_csbc_thresholds(t, t->csbc_bs00_q8);
    tog_postproc_init(&t->post_proc, &t->cfg);
    tog_landing_init(&t->landing, &t->cfg);
    /* Ensure velocity clamp accommodates acquired high-speed landing velocity */
    if (t->cfg.landing_pred_mode != TOG_LANDING_OFF) {
        int32_t min_phys_q8 = (t->landing.max_range + 2) << 8;
        if (t->cfg.max_phys_v_q8 < min_phys_q8) t->cfg.max_phys_v_q8 = min_phys_q8;
        if (t->cfg.max_accel_q8 < min_phys_q8)  t->cfg.max_accel_q8  = min_phys_q8;
    }

    if (t->cfg.surface_mode == TOG_SURFACE_AUTO) {
        apply_surface_profile(t, t->cfg.initial_surface);
    } else {
        t->active_surface = (t->active_filter == TOG_FILTER_CORNER3X3) ? TOG_SURFACE_DESK : TOG_SURFACE_GLASS;
        if (t->has_bs_table || t->cfg.fpn_mode == TOG_FPN_PIXEL_MED3) {
            int64_t kf_q8 = i32_min(t->cfg.keyframe_dist_q8, 2 * 256);
            int32_t eff_lag = (t->csbc_max_lag > 0) ? t->csbc_max_lag : 4;
            int64_t mx_q8 = i32_min(6 * 256, i32_max(640, (eff_lag * 256) - 128));
            t->kf_d2_q16  = kf_q8 * kf_q8;
            t->max_d2_q16 = mx_q8 * mx_q8;
        } else {
            int64_t kf_q8 = (int64_t)t->cfg.keyframe_dist_q8;
            int64_t mx_q8 = 6 * 256;
            t->kf_d2_q16  = kf_q8 * kf_q8;
            t->max_d2_q16 = mx_q8 * mx_q8;
        }
    }

    if (t->has_bs_table) {
        check_bs_s24_overflow(t);
    }
}

void tog_tracker_on_lift_land(TogTracker *t) {
    /* Capture pre-lift velocity & arm landing acquisition before clearing velocity */
    tog_landing_on_lift(&t->landing, t->vx_q8, t->vy_q8);
    t->has_ref           = false;
    t->ref_idx           = -1;
    t->ref_bg_level      = 0;
    t->last_dx_q8        = 0;
    t->last_dy_q8        = 0;
    t->vx_q8             = 0;
    t->vy_q8             = 0;
    t->consec_coast      = 0;
    t->in_coasting       = false;
    t->coast_recover_cnt = 0;
    t->consec_loss_cnt   = 0;
    t->bs_overest_cnt    = 0;
    if (t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_LIFECYCLE_0A && t->bs_valid) {
        t->bs_fast_adapt_rem = 2;
    }
    reset_csbc_scan_state(t);
}

void tog_tracker_on_sleep_wake(TogTracker *t, bool deep_sleep) {
    tog_tracker_on_lift_land(t);
    if (deep_sleep && t->has_bs_table) {
        memset(t->bs_table_q8, 0, sizeof(t->bs_table_q8));
        t->base_bs00_q8           = 0;
        t->csbc_bs00_q8           = 1;
        update_csbc_thresholds(t, 1);
        t->bg_cal_level           = 0;
        t->frame_ae_scale_q8      = 256;
        t->bs_valid               = false;
        t->csbc_updates           = 0;
        t->csbc_rejected          = 0;
        t->tl_csbc_updates        = 0;
        t->tl_csbc_rejected       = 0;
        t->csbc_warmup_done_frame = -1;
        t->cold_blind_frames      = 0;
        t->init_calib_ref_var_q8  = 0;
        t->bs_fast_adapt_rem      = 0;
        t->bs_overest_cnt         = 0;
        if (t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_ZERO_ANCHOR_COLD ||
            t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_LIFECYCLE_0A) {
            t->csbc_state = TOG_CSBC_STATE_INIT_CALIB;
        } else if (t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_COLD ||
                   t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_MINI_ANCHOR_COLD) {
            t->csbc_state = TOG_CSBC_STATE_COLD_WARMUP;
        }
    }
}

static void maybe_hill_climb_patch(
    TogTracker *t, int64_t patch[9], int32_t *dx_int, int32_t *dy_int, bool apply_csbc)
{
    if (!t->cfg.recenter_hill_climb) return;
    int64_t best_val = patch[4];
    int32_t best_dr = 0, best_dc = 0;
    for (int32_t r2 = 0; r2 < 3; ++r2) {
        for (int32_t c2 = 0; c2 < 3; ++c2) {
            if (r2 == 1 && c2 == 1) continue;
            int64_t v = patch[r2 * 3 + c2];
            if (v > best_val) {
                best_val = v;
                best_dr = r2 - 1;
                best_dc = c2 - 1;
            }
        }
    }
    if (best_dr == 0 && best_dc == 0) return;

    int32_t new_dx = *dx_int + best_dc;
    int32_t new_dy = *dy_int + best_dr;
    if (apply_csbc && t->has_bs_table) {
        int32_t lim_lag = t->csbc_max_lag - 1;
        if (i32_abs(new_dx) > lim_lag || i32_abs(new_dy) > lim_lag) return;
    }

    int64_t new_patch[9];
    for (int32_t dy2 = -1; dy2 <= 1; ++dy2) {
        for (int32_t dx2 = -1; dx2 <= 1; ++dx2) {
            int32_t old_r = 1 + best_dr + dy2;
            int32_t old_c = 1 + best_dc + dx2;
            if (old_r >= 0 && old_r <= 2 && old_c >= 0 && old_c <= 2) {
                new_patch[(dy2 + 1) * 3 + (dx2 + 1)] = patch[old_r * 3 + old_c];
            } else {
                new_patch[(dy2 + 1) * 3 + (dx2 + 1)] = eval_cov_fixed_q8(
                    t, t->ref_feat, t->cur_feat, new_dx + dx2, new_dy + dy2, apply_csbc);
                t->frame_recenter_evals++;
            }
        }
    }
    memcpy(patch, new_patch, sizeof(new_patch));
    *dx_int = new_dx;
    *dy_int = new_dy;
}

static int32_t ratio_q12_shift_sub(int32_t num, int32_t den) {
    if (den <= 0 || num <= 0) return 4096;
    uint64_t rem = ((uint64_t)(uint32_t)num << 13) + (uint32_t)den;
    uint64_t d   = (uint64_t)(uint32_t)den << 1;
    uint32_t q   = 0;
    for (int b = 14; b >= 0; --b) {
        uint64_t db = d << b;
        if (rem >= db) {
            rem -= db;
            q |= (1U << b);
        }
    }
    if (q < 1024U)  q = 1024U;
    if (q > 16384U) q = 16384U;
    return (int32_t)q;
}

static inline int16_t med3_i16(int16_t a, int16_t b, int16_t c) {
    if (a > b) { int16_t t = a; a = b; b = t; }
    if (b > c) { b = c; }
    return (a > b) ? a : b;
}

static void fill_zero_step_result(const TogTracker *t, int32_t frame_idx, bool kf_upd, TogStepResult *out) {
    if (!out) return;
    out->frame_idx       = frame_idx;
    out->out_dx_q8       = 0;
    out->out_dy_q8       = 0;
    out->raw_dx_q8       = 0;
    out->raw_dy_q8       = 0;
    out->out_global_x_q8 = t->out_global_x_q8;
    out->out_global_y_q8 = t->out_global_y_q8;
    out->best_score      = 0;
    out->squal_int       = 0;
    out->ref_idx         = t->ref_idx;
    out->kf_updated      = kf_upd;
    out->is_coasting     = false;
    out->active_surface  = t->active_surface;
    out->csbc_state      = t->csbc_state;
}

bool tog_tracker_step(
    TogTracker *t, const int16_t *raw_ptr, int roi_w, int roi_h, int raw_stride,
    int32_t frame_idx, TogStepResult *out_res)
{
    if (!t || !raw_ptr || roi_w <= 6 || roi_h <= 6 || roi_w > TOG_MAX_ROI_W || roi_h > TOG_MAX_ROI_H) {
        return false;
    }

    t->frames++;
    t->frame_csbc_scan_evals = 0;
    t->frame_recenter_evals  = 0;
    t->frame_ae_scale_q8     = 256;

    if (t->cfg.surface_mode == TOG_SURFACE_AUTO) {
        if (t->active_surface == TOG_SURFACE_GLASS) t->glass_frames++;
        else                                        t->desk_frames++;
    }

    /* Stage 0: AE sum >> 4 */
    int32_t ae_sum = 0;
    for (int y = 0; y < roi_h; ++y) {
        const int16_t *r = raw_ptr + y * raw_stride;
        for (int x = 0; x < roi_w; ++x) {
            ae_sum += (int32_t)r[x];
        }
    }
    int32_t bg_shr4 = i32_max(1, ae_sum >> 4);
    if (t->cfg.ae_scalar_mode == TOG_AE_SCALAR_RAW_SUM ||
        t->cfg.online_csbc_mode != TOG_ONLINE_CSBC_OFF ||
        t->cfg.fpn_mode == TOG_FPN_PIXEL_MED3) {
        t->cur_bg_level = bg_shr4;
    }

    /* Airborne / lift brightness envelope guard: preserve FPN/CSBC table across lift & land */
    if (t->cfg.fpn_mode == TOG_FPN_PIXEL_MED3 && t->px_fpn_init && t->px_fpn_bg > 0) {
        if ((int64_t)bg_shr4 * 100 < (int64_t)t->px_fpn_bg * 65 ||
            (int64_t)bg_shr4 * 100 > (int64_t)t->px_fpn_bg * 145) {
            t->has_ref       = false;
            t->vx_q8         = 0;
            t->vy_q8         = 0;
            t->last_dx_q8    = 0;
            t->last_dy_q8    = 0;
            t->consec_coast  = 0;
            t->in_coasting   = false;
            fill_zero_step_result(t, frame_idx, false, out_res);
            if (out_res) out_res->is_coasting = true;
            return true;
        }
    } else if (t->has_bs_table && t->cfg.csbc_cold_robust && t->csbc_updates > 0 && t->bg_cal_level > 0) {
        if ((int64_t)bg_shr4 * 100 < (int64_t)t->bg_cal_level * 65 ||
            (int64_t)bg_shr4 * 100 > (int64_t)t->bg_cal_level * 145) {
            t->has_ref        = false;
            t->vx_q8          = 0;
            t->vy_q8          = 0;
            t->last_dx_q8     = 0;
            t->last_dy_q8     = 0;
            t->consec_coast   = 0;
            t->in_coasting    = false;
            t->bs_overest_cnt = 0;
            fill_zero_step_result(t, frame_idx, false, out_res);
            if (out_res) out_res->is_coasting = true;
            return true;
        }
    }

    const int16_t *filt_in_ptr = raw_ptr;
    int filt_in_stride = raw_stride;
    if (t->cfg.fpn_mode == TOG_FPN_PIXEL_MED3) {
        const int32_t npix = roi_w * roi_h;
        if (!t->px_fpn_init) {
            for (int y = 0; y < roi_h; ++y) {
                const int16_t *r = raw_ptr + y * raw_stride;
                int16_t *s0  = t->tl_ref_feat + y * roi_w;
                int16_t *fpn = t->anchor_feat + y * roi_w;
                for (int x = 0; x < roi_w; ++x) {
                    int16_t v = r[x];
                    s0[x]  = v;
                    fpn[x] = (int16_t)(v << 4);
                }
            }
            t->px_fpn_init   = true;
            t->px_fpn_stage  = 0;
            t->px_fpn_bg     = bg_shr4;
            t->px_travel_q8  = 0;
            t->px_snap_dx_q8 = 0;
            t->px_snap_dy_q8 = 0;
            t->px_snap_frame = frame_idx;
            t->csbc_updates  = 1;
        }
        int32_t sc_q12 = 4096;
        if (t->px_fpn_bg > 0 && i32_abs(bg_shr4 - t->px_fpn_bg) * 256 > t->px_fpn_bg * 2) {
            sc_q12 = ratio_q12_shift_sub(bg_shr4, t->px_fpn_bg);
        }
        const int16_t *fpn_q4 = t->anchor_feat;
        for (int y = 0; y < roi_h; ++y) {
            const int16_t *r = raw_ptr + y * raw_stride;
            const int16_t *f = fpn_q4 + y * roi_w;
            int16_t *dst     = t->px_clean_raw + y * roi_w;
            for (int x = 0; x < roi_w; ++x) {
                int32_t f_cur = (sc_q12 == 4096)
                              ? (((int32_t)f[x] + 8) >> 4)
                              : ((((int32_t)f[x] * sc_q12) + 32768) >> 16);
                dst[x] = (int16_t)((int32_t)r[x] - f_cur);
            }
        }
        (void)npix;
        filt_in_ptr    = t->px_clean_raw;
        filt_in_stride = roi_w;
    }

    /* Stage 1: 0-multiplier filter */
    int32_t fw = 0, fh = 0, frame_sat_cnt = 0;
    preprocess_frame(t, filt_in_ptr, roi_w, roi_h, filt_in_stride, t->cur_feat, &fw, &fh, &frame_sat_cnt);
    t->feat_w = fw;
    t->feat_h = fh;
    const size_t feat_bytes = (size_t)(fw * fh) * sizeof(int16_t);

    /* First frame initialization */
    if (!t->has_ref) {
        memcpy(t->ref_feat, t->cur_feat, feat_bytes);
        t->has_ref      = true;
        t->ref_idx      = frame_idx;
        t->ref_bg_level = t->cur_bg_level;
        if (t->landing.mode != TOG_LANDING_OFF && t->landing.state == TOG_LAND_ARMED) {
            t->landing.state = TOG_LAND_ACQUIRING;
            t->landing.total_triggers++;
            if (t->landing.mode == TOG_LANDING_PYRAMID || t->landing.mode == TOG_LANDING_PROJ1D) {
                tog_landing_save_raw(&t->landing, raw_ptr, roi_w, roi_h, raw_stride);
            }
        }
        if (t->has_bs_table &&
            t->cfg.online_csbc_mode != TOG_ONLINE_CSBC_COLD &&
            t->cfg.online_csbc_mode != TOG_ONLINE_CSBC_MINI_ANCHOR_COLD &&
            t->cfg.online_csbc_mode != TOG_ONLINE_CSBC_ZERO_ANCHOR_COLD &&
            t->cfg.online_csbc_mode != TOG_ONLINE_CSBC_LIFECYCLE_0A &&
            t->bg_cal_level <= 0 && t->cur_bg_level > 0) {
            t->bg_cal_level = t->cur_bg_level;
        }
        if (t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_ZERO_ANCHOR_COLD ||
            t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_LIFECYCLE_0A) {
            if (!t->bs_valid) {
                t->init_calib_ref_var_q8 = (int32_t)eval_cov_fixed_q8(t, t->cur_feat, t->cur_feat, 0, 0, false);
            }
        } else if (t->cfg.online_csbc_mode != TOG_ONLINE_CSBC_OFF && t->has_bs_table) {
            refresh_csbc_anchor(t, t->cur_feat, frame_idx, 0, false);
        }
        fill_zero_step_result(t, frame_idx, false, out_res);
        return true;
    }

    /* High-speed landing velocity acquisition (Skating guard: Plan 1/2/3) */
    if (t->landing.mode != TOG_LANDING_OFF && t->landing.state == TOG_LAND_ACQUIRING) {
        int32_t locked_vx_q8 = 0, locked_vy_q8 = 0;
        bool timed_out = false;
        bool locked = tog_landing_step(
            &t->landing, raw_ptr, roi_w, roi_h, raw_stride,
            t->ref_feat, t->cur_feat, fw, fh,
            t->has_bs_table, t->csbc_max_lag,
            (TogEvalCovFn)eval_cov_fixed_q8, t,
            &locked_vx_q8, &locked_vy_q8, &timed_out);

        /* Always refresh ref_feat every frame during acquisition so large inter-frame shifts stay in bounds */
        memcpy(t->ref_feat, t->cur_feat, feat_bytes);
        t->ref_idx      = frame_idx;
        t->ref_bg_level = t->cur_bg_level;
        t->last_dx_q8   = 0;
        t->last_dy_q8   = 0;
        if ((t->landing.mode == TOG_LANDING_PYRAMID || t->landing.mode == TOG_LANDING_PROJ1D) &&
            !locked && !timed_out) {
            tog_landing_save_raw(&t->landing, raw_ptr, roi_w, roi_h, raw_stride);
        }
        if (locked) {
            /* Seed tracker predictor so the very next frame's 3x3 window centers right on true motion! */
            t->vx_q8 = locked_vx_q8;
            t->vy_q8 = locked_vy_q8;
        } else if (timed_out) {
            t->vx_q8 = 0;
            t->vy_q8 = 0;
        }
        fill_zero_step_result(t, frame_idx, true, out_res);
        return true;
    }

    /* Plan B (zero_anchor_cold / lifecycle_0a) Phase 1 INIT_CALIB */
    if ((t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_ZERO_ANCHOR_COLD ||
         t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_LIFECYCLE_0A) &&
        t->has_bs_table && !t->bs_valid) {
        int32_t cur_raw_var_q8 = (int32_t)eval_cov_fixed_q8(t, t->cur_feat, t->cur_feat, 0, 0, false);
        if (!update_auto_surface_fsm(t, raw_ptr, roi_w, roi_h, raw_stride, frame_idx, cur_raw_var_q8)) {
            bool kf_upd = step_zero_anchor_init_calib(t, frame_idx, cur_raw_var_q8);
            if (t->frame_csbc_scan_evals > t->max_corr_evals_per_frame) {
                t->max_corr_evals_per_frame = t->frame_csbc_scan_evals;
            }
            fill_zero_step_result(t, frame_idx, kf_upd, out_res);
        } else {
            fill_zero_step_result(t, frame_idx, true, out_res);
        }
        return true;
    }

    /* Plan A (cold / mini_anchor_cold, K>0) 1st-table warmup window */
    if ((t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_COLD ||
         t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_MINI_ANCHOR_COLD) &&
        t->has_bs_table && t->csbc_updates == 0 && t->cfg.csbc_scan_lags_per_frame > 0) {
        int32_t cur_raw_var_q8 = (int32_t)eval_cov_fixed_q8(t, t->cur_feat, t->cur_feat, 0, 0, false);
        bool kf_upd = false;
        if (!update_auto_surface_fsm(t, raw_ptr, roi_w, roi_h, raw_stride, frame_idx, cur_raw_var_q8)) {
            kf_upd = update_online_csbc_fsm(
                t, frame_idx, 0, 0, false, true, NULL, 0, -1, cur_raw_var_q8, 14);
        } else {
            kf_upd = true;
        }
        if (t->frame_csbc_scan_evals > t->max_corr_evals_per_frame) {
            t->max_corr_evals_per_frame = t->frame_csbc_scan_evals;
        }
        fill_zero_step_result(t, frame_idx, kf_upd, out_res);
        return true;
    }

    /* AE pure scalar B_S linkage (1x/frame) */
    if (t->cfg.ae_scalar_mode == TOG_AE_SCALAR_RAW_SUM &&
        t->bg_cal_level > 0 && t->base_bs00_q8 > 0 && t->cur_bg_level > 0) {
        int32_t rc = tog_ratio_q8_clamp_2x(t->cur_bg_level, t->bg_cal_level);
        int32_t sc_self_q8 = i32_clamp((int32_t)tog_sym_round_rshift((int64_t)rc * rc, 8), 64, 1024);
        update_csbc_thresholds(t, (int32_t)tog_sym_round_rshift((int64_t)t->base_bs00_q8 * sc_self_q8, 8));
        if (t->ref_bg_level > 0) {
            int32_t rr = tog_ratio_q8_clamp_2x(t->ref_bg_level, t->bg_cal_level);
            int32_t ae_sc = i32_clamp((int32_t)tog_sym_round_rshift((int64_t)rr * rc, 8), 64, 1024);
            t->frame_ae_scale_q8 = ae_sc;
            if (!t->ae_scale_initialized) {
                t->ae_scale_min_q8 = ae_sc;
                t->ae_scale_max_q8 = ae_sc;
                t->ae_scale_initialized = true;
            } else {
                if (ae_sc < t->ae_scale_min_q8) t->ae_scale_min_q8 = ae_sc;
                if (ae_sc > t->ae_scale_max_q8) t->ae_scale_max_q8 = ae_sc;
            }
        }
    }

    /* Predicted search center */
    int32_t pred_x_q8 = t->last_dx_q8 + t->vx_q8;
    int32_t pred_y_q8 = t->last_dy_q8 + t->vy_q8;
    int32_t px = (int32_t)tog_sym_round_rshift(pred_x_q8, 8);
    int32_t py = (int32_t)tog_sym_round_rshift(pred_y_q8, 8);

    const int32_t r = i32_clamp(t->cfg.search_radius, 1, 3);
    const int32_t side = 2 * r + 1;
    int64_t surface[49]; /* max r=3 => 7x7 */
    int64_t best_score = -(((int64_t)1) << 40);
    int32_t u_idx = r;
    int32_t v_idx = r;

    for (int32_t dy = -r; dy <= r; ++dy) {
        for (int32_t dx = -r; dx <= r; ++dx) {
            int64_t sc = eval_cov_fixed_q8(t, t->ref_feat, t->cur_feat, px + dx, py + dy, true);
            surface[(dy + r) * side + (dx + r)] = sc;
            if (sc > best_score) {
                best_score = sc;
                u_idx = dx + r;
                v_idx = dy + r;
            }
        }
    }

    bool kf_updated  = false;
    bool is_coasting = false;
    int32_t squal_int = 0;
    int32_t fdx_q8 = 0, fdy_q8 = 0;
    int32_t dx_q8 = 0, dy_q8 = 0;

    int32_t cur_raw_var_q8 = (int32_t)eval_cov_fixed_q8(t, t->cur_feat, t->cur_feat, 0, 0, false);

    const bool is_px_med3 = (t->cfg.fpn_mode == TOG_FPN_PIXEL_MED3);
    if (t->has_bs_table || is_px_med3) {
        int32_t cur_var_q8 = is_px_med3 ? cur_raw_var_q8 : (cur_raw_var_q8 - t->csbc_bs00_q8);
        squal_int = (cur_var_q8 > 0) ? (int32_t)(((int64_t)cur_var_q8 * 25) >> 8) : 0;

        int32_t eff_th_var = t->th_coast_var_q8;
        int32_t eff_th_sc  = t->th_coast_sc_q8;
        if (is_px_med3) {
            int32_t sh_c = i32_clamp(t->feat_shift, 0, 4);
            eff_th_var = i32_max(8, 96 >> (2 * sh_c));
            eff_th_sc  = i32_max(4, eff_th_var >> 1);
        }

        bool raw_energy_ok = (best_score >= eff_th_sc) && (cur_var_q8 >= eff_th_var);
        if (raw_energy_ok && (t->cfg.csbc_cold_robust || is_px_med3) && cur_var_q8 > 0 && best_score > (cur_var_q8 << 1)) {
            /* Cauchy-Schwarz physical sanity guard: net cross-cov > 2x auto-var is impossible for real dust */
            raw_energy_ok = false;
        }
        if (raw_energy_ok && (t->cfg.csbc_cold_robust || is_px_med3)) {
            /*
             * Zero-Cross-Correlation (ZCC) anti-aliasing / anti-runaway guard (+1 eval only when |lag|>=2):
             * If the 3x3 window drifted onto a periodic/bandpass-ringing sidelobe (|dx|>=2 or |dy|>=2)
             * while zero-displacement (0,0) matches equally well or better (zcc * 16 >= best_score * 15),
             * halt the false runaway immediately and reset velocity/reference!
             */
            int32_t cand_dx = px + (u_idx - r);
            int32_t cand_dy = py + (v_idx - r);
            if (i32_abs(cand_dx) >= 2 || i32_abs(cand_dy) >= 2) {
                int64_t zcc = eval_cov_fixed_q8(t, t->ref_feat, t->cur_feat, 0, 0, true);
                if (zcc > 0 && zcc >= best_score) {
                    raw_energy_ok = false;
                    t->vx_q8 = 0;
                    t->vy_q8 = 0;
                    t->consec_coast = (t->cfg.max_coast_frames > 0) ? t->cfg.max_coast_frames : t->consec_coast;
                }
            }
        }
        if (raw_energy_ok && t->cfg.coast_sim_thd_q8 > 0) {
            /*
             * Textureless white-noise drift guard (0 divisions, 0 SRAM):
             * Pure temporal sensor noise has large single-frame cur_var_q8 (~20,000)
             * yet low inter-frame best_score (~2,500 => rho ~0.12-0.23), and its 9
             * independent lags fool Peak-to-Mean sharpness. Enforcing
             * best_score / cur_var_q8 >= CoastSimThdQ8 / 256 cleanly blocks noise jumps.
             */
            if (best_score <= 0 || cur_var_q8 <= 0 ||
                (best_score << 8) < (int64_t)cur_var_q8 * t->cfg.coast_sim_thd_q8) {
                raw_energy_ok = false;
            }
        }
        if (t->landing.mode != TOG_LANDING_OFF) {
            /*
             * CSBC Glass mid-flight loss-of-lock fuse (only when LandingPredMode != off):
             * Distinguishes clean textureless glass coasting (low cur_var_q8) from true
             * high-speed dust-present window miss so clean glass gaps still coast cleanly.
             */
            bool glass_fast_lost = (!raw_energy_ok) &&
                                   (cur_var_q8 >= (t->th_kf_var_q8 << 1)) &&
                                   ((i32_abs(t->vx_q8) > 512) || (i32_abs(t->vy_q8) > 512));
            if (glass_fast_lost) {
                t->consec_loss_cnt++;
                if (t->consec_loss_cnt >= 2) {
                    t->consec_loss_cnt = 0;
                    t->loss_reacq_count++;
                    tog_landing_on_lift(&t->landing, t->vx_q8, t->vy_q8);
                    memcpy(t->ref_feat, t->cur_feat, feat_bytes);
                    t->ref_idx              = frame_idx;
                    t->ref_bg_level         = t->cur_bg_level;
                    t->last_dx_q8           = 0;
                    t->last_dy_q8           = 0;
                    t->vx_q8                = 0;
                    t->vy_q8                = 0;
                    t->in_coasting          = false;
                    t->consec_coast         = 0;
                    t->coast_recover_cnt    = 0;
                    t->landing.state        = TOG_LAND_ACQUIRING;
                    t->landing.total_triggers++;
                    if (t->landing.mode == TOG_LANDING_PYRAMID || t->landing.mode == TOG_LANDING_PROJ1D) {
                        tog_landing_save_raw(&t->landing, raw_ptr, roi_w, roi_h, raw_stride);
                    }
                    fill_zero_step_result(t, frame_idx, true, out_res);
                    return true;
                }
            } else if (raw_energy_ok) {
                t->consec_loss_cnt = 0;
            }
        }
        bool sharp_ok = true;
        if (t->cfg.coast_sharp_thd_q8 > 0) {
            if (best_score <= 0) {
                sharp_ok = false;
            } else {
                int64_t sum9 = 0;
                if (r == 1) {
                    for (int32_t i = 0; i < 9; ++i) sum9 += surface[i];
                } else {
                    int32_t u0 = i32_clamp(u_idx, 1, 2 * r - 1);
                    int32_t v0 = i32_clamp(v_idx, 1, 2 * r - 1);
                    for (int32_t sy = v0 - 1; sy <= v0 + 1; ++sy) {
                        for (int32_t sx = u0 - 1; sx <= u0 + 1; ++sx) {
                            sum9 += surface[sy * side + sx];
                        }
                    }
                }
                int64_t sharp_margin = 9 * best_score - sum9;
                int64_t sharp_req = (best_score * t->cfg.coast_sharp_thd_q8) >> 5;
                const int64_t s32_hi = (((int64_t)1) << 31) - 1;
                const int64_t s32_lo = -(((int64_t)1) << 31);
                if (sharp_margin > s32_hi || sharp_margin < s32_lo ||
                    sharp_req > s32_hi || sharp_req < s32_lo) {
                    t->overflow_count++;
                }
                sharp_ok = (sharp_margin >= sharp_req);
            }
        }

        if (!raw_energy_ok || !sharp_ok) {
            if (raw_energy_ok && !sharp_ok) t->coast_sharp_rejects++;
            is_coasting = true;
            t->in_coasting = true;
            t->coast_recover_cnt = 0;
        } else if (t->in_coasting && t->cfg.coast_exit_count > 1) {
            t->coast_recover_cnt++;
            if (t->coast_recover_cnt < t->cfg.coast_exit_count) {
                is_coasting = true;
                t->coast_exit_holds++;
            } else {
                is_coasting = false;
                t->in_coasting = false;
                t->coast_recover_cnt = 0;
            }
        } else {
            is_coasting = false;
            t->in_coasting = false;
            t->coast_recover_cnt = 0;
        }

        bool coast_halted = false;
        if (is_coasting) {
            if (t->cfg.max_coast_frames > 0 && t->consec_coast >= t->cfg.max_coast_frames) {
                /* Runaway skating guard: halt inertia cleanly and refresh ref_feat so new dust wakes immediately */
                coast_halted = true;
                t->vx_q8 = 0;
                t->vy_q8 = 0;
                fdx_q8   = 0;
                fdy_q8   = 0;
                dx_q8    = 0;
                dy_q8    = 0;
                update_velocity_fixed(t, 0, 0, true);
            } else {
                fdx_q8 = t->vx_q8;
                fdy_q8 = t->vy_q8;
                dx_q8  = t->last_dx_q8 + fdx_q8;
                dy_q8  = t->last_dy_q8 + fdy_q8;
                update_velocity_fixed(t, fdx_q8, fdy_q8, true);
            }
        } else {
            if (u_idx == r && v_idx == r) t->center_hit_frames++;
            else if (u_idx == 0 || u_idx == 2 * r || v_idx == 0 || v_idx == 2 * r) t->border_hit_frames++;

            int32_t dx_int = px + (u_idx - r);
            int32_t dy_int = py + (v_idx - r);
            int64_t patch[9];

            if (u_idx > 0 && u_idx < 2 * r && v_idx > 0 && v_idx < 2 * r) {
                for (int32_t dy2 = -1; dy2 <= 1; ++dy2) {
                    for (int32_t dx2 = -1; dx2 <= 1; ++dx2) {
                        patch[(dy2 + 1) * 3 + (dx2 + 1)] = surface[(v_idx + dy2) * side + (u_idx + dx2)];
                    }
                }
            } else {
                t->recenter_frames++;
                for (int32_t dy2 = -1; dy2 <= 1; ++dy2) {
                    for (int32_t dx2 = -1; dx2 <= 1; ++dx2) {
                        int32_t sv = v_idx + dy2;
                        int32_t su = u_idx + dx2;
                        if (sv >= 0 && sv <= 2 * r && su >= 0 && su <= 2 * r) {
                            patch[(dy2 + 1) * 3 + (dx2 + 1)] = surface[sv * side + su];
                        } else {
                            patch[(dy2 + 1) * 3 + (dx2 + 1)] = eval_cov_fixed_q8(
                                t, t->ref_feat, t->cur_feat, dx_int + dx2, dy_int + dy2, true);
                            t->frame_recenter_evals++;
                        }
                    }
                }
                maybe_hill_climb_patch(t, patch, &dx_int, &dy_int, true);
            }

            bool ridge_reject = false;
            if (t->cfg.coast_ridge_thd_q8 > 0) {
                /*
                 * 1D Parallel-Line Aperture Guard (rotation-invariant Hessian isotropy):
                 *   R_iso = 4 * det(H) / tr(H)^2 in [0, 1] (Q.8 = 256).
                 * Normalized via CLZ shift to <=12-bit signed so det/tr^2 fit S26 with 0 overflow.
                 * When R_iso < CoastRidgeThdQ8/256 (elongated 1D ridge), coast smoothly along
                 * existing velocity instead of jumping 45 deg along normal flow.
                 */
                int64_t dx_sum = (2 * patch[1] - patch[2] - patch[0])
                               + (2 * patch[4] - patch[5] - patch[3])
                               + (2 * patch[7] - patch[8] - patch[6]);
                int64_t dy_sum = (2 * patch[3] - patch[6] - patch[0])
                               + (2 * patch[4] - patch[7] - patch[1])
                               + (2 * patch[5] - patch[8] - patch[2]);
                int64_t d_x = dx_sum << 2;
                int64_t d_y = dy_sum << 2;
                int64_t d_diag = patch[8] - patch[6] - patch[2] + patch[0];
                int64_t a_5 = (d_diag << 1) + d_diag;
                if (d_x <= 0 || d_y <= 0) {
                    ridge_reject = true;
                } else {
                    int64_t mag = d_x;
                    if (d_y > mag) mag = d_y;
                    int64_t abs_a5 = (a_5 < 0) ? -a_5 : a_5;
                    if (abs_a5 > mag) mag = abs_a5;
                    int sh = 0;
                    while (mag > 4095) {
                        mag >>= 1;
                        sh++;
                    }
                    int64_t sdx = d_x >> sh;
                    int64_t sdy = d_y >> sh;
                    int64_t sa5 = a_5 >> sh;
                    int64_t det = sdx * sdy - sa5 * sa5;
                    int64_t tr  = sdx + sdy;
                    if (det <= 0 || (det << 10) < (tr * tr) * (int64_t)t->cfg.coast_ridge_thd_q8) {
                        ridge_reject = true;
                    }
                }
            }

            if (ridge_reject) {
                is_coasting = true;
                t->in_coasting = true;
                t->coast_recover_cnt = 0;
                t->coast_sharp_rejects++;
                if (t->cfg.max_coast_frames > 0 && t->consec_coast >= t->cfg.max_coast_frames) {
                    coast_halted = true;
                    t->vx_q8 = 0;
                    t->vy_q8 = 0;
                    fdx_q8   = 0;
                    fdy_q8   = 0;
                    dx_q8    = 0;
                    dy_q8    = 0;
                    update_velocity_fixed(t, 0, 0, true);
                } else {
                    fdx_q8 = t->vx_q8;
                    fdy_q8 = t->vy_q8;
                    dx_q8  = t->last_dx_q8 + fdx_q8;
                    dy_q8  = t->last_dy_q8 + fdy_q8;
                    update_velocity_fixed(t, fdx_q8, fdy_q8, true);
                }
            } else {
                TogSubpelOut sp = tog_subpel_eval_ex(
                    patch, t->cfg.subpixel_mode, t->subpel_bit,
                    t->cfg.subpel_clamp63, t->cfg.subpel_den_damp_q12);
                if (sp.abs_det_or_den > t->max_subpel_det) t->max_subpel_det = sp.abs_det_or_den;
                t->overflow_count += (uint32_t)sp.ovf_cnt;
                if (sp.used_fallback_1d) t->subpel_fallback_1d_count++;

                int q_shift = 8 - t->subpel_bit;
                dx_q8  = ((dx_int << t->subpel_bit) + sp.dx_q) << q_shift;
                dy_q8  = ((dy_int << t->subpel_bit) + sp.dy_q) << q_shift;
                fdx_q8 = dx_q8 - t->last_dx_q8;
                fdy_q8 = dy_q8 - t->last_dy_q8;
                update_velocity_fixed(t, fdx_q8, fdy_q8, false);
            }
        }

        t->global_x_q8 += fdx_q8;
        t->global_y_q8 += fdy_q8;
        t->last_dx_q8   = dx_q8;
        t->last_dy_q8   = dy_q8;

        const int16_t *tl_ref_ptr = t->ref_feat;
        int32_t tl_ref_bg  = t->ref_bg_level;
        int32_t tl_ref_idx = t->ref_idx;
        if (t->has_bs_table &&
            (t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_ZERO_ANCHOR_COLD ||
             t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_LIFECYCLE_0A)) {
            memcpy(t->tl_ref_feat, t->ref_feat, feat_bytes);
            tl_ref_ptr = t->tl_ref_feat;
        }

        int64_t dist2_q16 = (int64_t)t->last_dx_q8 * t->last_dx_q8 + (int64_t)t->last_dy_q8 * t->last_dy_q8;
        int32_t eff_kf_var = is_px_med3 ? eff_th_var : t->th_kf_var_q8;
        if (coast_halted || (dist2_q16 >= t->kf_d2_q16 && cur_var_q8 >= eff_kf_var) || (dist2_q16 >= t->max_d2_q16)) {
            memcpy(t->ref_feat, t->cur_feat, feat_bytes);
            t->ref_idx      = frame_idx;
            t->ref_bg_level = t->cur_bg_level;
            t->last_dx_q8   = 0;
            t->last_dy_q8   = 0;
            t->keyframe_updates++;
            kf_updated = true;
        }

        if (is_px_med3 && t->px_fpn_init) {
            t->px_travel_q8 += i32_abs(fdx_q8) + i32_abs(fdy_q8);
            int32_t inv_q12 = ratio_q12_shift_sub(t->px_fpn_bg, bg_shr4);
            if (t->px_fpn_stage == 0 && t->px_travel_q8 >= (4 * 256)) {
                int32_t fwd_q12 = ratio_q12_shift_sub(bg_shr4, t->px_fpn_bg);
                for (int y = 0; y < roi_h; ++y) {
                    const int16_t *r_row = raw_ptr + y * raw_stride;
                    const int16_t *s0 = t->tl_ref_feat + y * roi_w;
                    int16_t *s1  = t->px_snap1 + y * roi_w;
                    int16_t *fpn = t->anchor_feat + y * roi_w;
                    int16_t *cln = t->px_clean_raw + y * roi_w;
                    for (int x = 0; x < roi_w; ++x) {
                        int16_t rn = (int16_t)((((int32_t)r_row[x] * inv_q12) + 2048) >> 12);
                        s1[x]  = rn;
                        fpn[x] = (int16_t)(((int32_t)s0[x] + (int32_t)rn) << 3);
                        int32_t f_cur = (((int32_t)fpn[x] * fwd_q12) + 32768) >> 16;
                        cln[x] = (int16_t)((int32_t)r_row[x] - f_cur);
                    }
                }
                int32_t nfw = 0, nfh = 0, nsat = 0;
                preprocess_frame(t, t->px_clean_raw, roi_w, roi_h, roi_w, t->ref_feat, &nfw, &nfh, &nsat);
                t->last_dx_q8   = 0;
                t->last_dy_q8   = 0;
                t->px_fpn_stage = 1;
                t->px_travel_q8 = 0;
                t->csbc_updates++;
                kf_updated = true;
            } else if (t->px_fpn_stage == 1 && t->px_travel_q8 >= (4 * 256)) {
                int32_t fwd_q12 = ratio_q12_shift_sub(bg_shr4, t->px_fpn_bg);
                for (int y = 0; y < roi_h; ++y) {
                    const int16_t *r_row = raw_ptr + y * raw_stride;
                    const int16_t *s0 = t->tl_ref_feat + y * roi_w;
                    int16_t *s1  = t->px_snap1 + y * roi_w;
                    int16_t *fpn = t->anchor_feat + y * roi_w;
                    int16_t *cln = t->px_clean_raw + y * roi_w;
                    for (int x = 0; x < roi_w; ++x) {
                        int16_t rn = (int16_t)((((int32_t)r_row[x] * inv_q12) + 2048) >> 12);
                        int16_t m  = med3_i16(s0[x], s1[x], rn); /* 0px, 4px, 8px => frees narrow speck immediately */
                        s1[x]  = rn;                             /* promote 8px frame for 0-8-16px wide-smudge med3 */
                        fpn[x] = (int16_t)((int32_t)m << 4);
                        int32_t f_cur = (((int32_t)fpn[x] * fwd_q12) + 32768) >> 16;
                        cln[x] = (int16_t)((int32_t)r_row[x] - f_cur);
                    }
                }
                int32_t nfw = 0, nfh = 0, nsat = 0;
                preprocess_frame(t, t->px_clean_raw, roi_w, roi_h, roi_w, t->ref_feat, &nfw, &nfh, &nsat);
                t->last_dx_q8   = 0;
                t->last_dy_q8   = 0;
                t->px_fpn_stage = 2;
                t->px_travel_q8 = 0;
                t->csbc_updates++;
                kf_updated = true;
            } else if (t->px_fpn_stage == 2 && t->px_travel_q8 >= (8 * 256)) {
                int32_t fwd_q12 = ratio_q12_shift_sub(bg_shr4, t->px_fpn_bg);
                for (int y = 0; y < roi_h; ++y) {
                    const int16_t *r_row = raw_ptr + y * raw_stride;
                    const int16_t *s0 = t->tl_ref_feat + y * roi_w;
                    const int16_t *s1 = t->px_snap1 + y * roi_w;
                    int16_t *fpn = t->anchor_feat + y * roi_w;
                    int16_t *cln = t->px_clean_raw + y * roi_w;
                    for (int x = 0; x < roi_w; ++x) {
                        int16_t rn = (int16_t)((((int32_t)r_row[x] * inv_q12) + 2048) >> 12);
                        int16_t m  = med3_i16(s0[x], s1[x], rn); /* 0px, 12px, 24px => erases up to 11px wide smudges! */
                        fpn[x] = (int16_t)((int32_t)m << 4);
                        int32_t f_cur = (((int32_t)fpn[x] * fwd_q12) + 32768) >> 16;
                        cln[x] = (int16_t)((int32_t)r_row[x] - f_cur);
                    }
                }
                int32_t nfw = 0, nfh = 0, nsat = 0;
                preprocess_frame(t, t->px_clean_raw, roi_w, roi_h, roi_w, t->ref_feat, &nfw, &nfh, &nsat);
                t->last_dx_q8   = 0;
                t->last_dy_q8   = 0;
                t->px_fpn_stage = 3;
                t->px_travel_q8 = 0;
                t->csbc_updates++;
                kf_updated = true;
            } else if (t->px_fpn_stage >= 3 && t->px_travel_q8 >= (16 * 256)) {
                for (int y = 0; y < roi_h; ++y) {
                    const int16_t *r_row = raw_ptr + y * raw_stride;
                    int16_t *fpn = t->anchor_feat + y * roi_w;
                    for (int x = 0; x < roi_w; ++x) {
                        int32_t rn_q4 = (((int32_t)r_row[x] * inv_q12) + 128) >> 8;
                        int32_t diff  = i32_clamp(rn_q4 - (int32_t)fpn[x], -16, 16);
                        fpn[x] = (int16_t)((int32_t)fpn[x] + (diff >> 2));
                    }
                }
                t->px_travel_q8 = 0;
                t->csbc_updates++;
            }
        }

        if (t->has_bs_table &&
            ((t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_LIFECYCLE_0A && t->bs_valid) ||
             (t->cfg.csbc_cold_robust && t->csbc_updates > 0))) {
            bool bg_match = (t->bg_cal_level <= 0) ||
                            ((int64_t)bg_shr4 * 5 >= (int64_t)t->bg_cal_level * 4 &&
                             (int64_t)bg_shr4 * 4 <= (int64_t)t->bg_cal_level * 5);
            bool overest = bg_match && (cur_raw_var_q8 > 0 && cur_raw_var_q8 < (int32_t)(((int64_t)t->csbc_bs00_q8 * 3) >> 2));
            if (overest) {
                t->bs_overest_cnt++;
                int32_t overest_lim = (t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_LIFECYCLE_0A) ? 16 : 24;
                if (t->bs_overest_cnt >= overest_lim) {
                    const int32_t Lc = t->csbc_max_lag;
                    const int32_t side_c = 2 * Lc + 1;
                    const int32_t total_c = side_c * side_c;
                    for (int32_t i = 0; i < total_c; ++i) {
                        t->bs_table_q8[i] = (int32_t)tog_sym_round_rshift((int64_t)t->bs_table_q8[i] * 3, 2);
                    }
                    check_bs_s24_overflow(t);
                    t->base_bs00_q8 = i32_max(1, t->bs_table_q8[Lc * side_c + Lc]);
                    update_csbc_thresholds(t, t->base_bs00_q8);
                    t->bs_overest_cnt = 0;
                    if (t->cfg.online_csbc_mode == TOG_ONLINE_CSBC_LIFECYCLE_0A) {
                        t->bs_fast_adapt_rem = 2;
                    }
                }
            } else {
                t->bs_overest_cnt = 0;
            }
        }

        int32_t rem_scan_budget = i32_max(0, 14 - (side * side + t->frame_recenter_evals));
        if (update_auto_surface_fsm(t, raw_ptr, roi_w, roi_h, raw_stride, frame_idx, cur_raw_var_q8)) {
            kf_updated = true;
        } else if (update_online_csbc_fsm(
            t, frame_idx, fdx_q8, fdy_q8, is_coasting,
            raw_energy_ok, tl_ref_ptr, tl_ref_bg, tl_ref_idx,
            cur_raw_var_q8, rem_scan_budget)) {
            kf_updated = true;
        }
    } else {
        /* Non-CSBC path (e.g. 4-bit Corner3x3 desk or 2602 box2_saddle3) */
        if (t->landing.mode != TOG_LANDING_OFF) {
            /*
             * Runaway / loss-of-lock fuse (only active when LandingPredMode != off,
             * leaving offline LandingPredMode==off 100% bit-exact with Python):
             * If correlation collapses (<12.5% of auto-correlation or <=0) for 2
             * consecutive frames while moving (>2 px/f), halt runaway immediately,
             * refresh reference, and re-trigger landing velocity acquisition!
             */
            bool corr_lost = (best_score <= 0) ||
                             (cur_raw_var_q8 > 0 && (best_score * 8 < (int64_t)cur_raw_var_q8));
            bool fast_vel  = (i32_abs(t->vx_q8) > 512) || (i32_abs(t->vy_q8) > 512);
            if (corr_lost && fast_vel) {
                t->consec_loss_cnt++;
                if (t->consec_loss_cnt >= 2) {
                    t->consec_loss_cnt = 0;
                    t->loss_reacq_count++;
                    tog_landing_on_lift(&t->landing, t->vx_q8, t->vy_q8);
                    memcpy(t->ref_feat, t->cur_feat, feat_bytes);
                    t->ref_idx              = frame_idx;
                    t->ref_bg_level         = t->cur_bg_level;
                    t->last_dx_q8           = 0;
                    t->last_dy_q8           = 0;
                    t->vx_q8                = 0;
                    t->vy_q8                = 0;
                    t->landing.state        = TOG_LAND_ACQUIRING;
                    t->landing.total_triggers++;
                    if (t->landing.mode == TOG_LANDING_PYRAMID || t->landing.mode == TOG_LANDING_PROJ1D) {
                        tog_landing_save_raw(&t->landing, raw_ptr, roi_w, roi_h, raw_stride);
                    }
                    fill_zero_step_result(t, frame_idx, true, out_res);
                    return true;
                }
            } else if (!corr_lost) {
                t->consec_loss_cnt = 0;
            }
        }

        uint32_t sq_ovf = 0;
        int32_t squal_q8 = compute_squal_lap_var_q8(t->cur_feat, fw, fh, &sq_ovf);
        t->overflow_count += sq_ovf;
        squal_int = floor_rshift_i32(squal_q8, 8);

        if (u_idx == r && v_idx == r) t->center_hit_frames++;
        else if (u_idx == 0 || u_idx == 2 * r || v_idx == 0 || v_idx == 2 * r) t->border_hit_frames++;

        int32_t dx_int = px + (u_idx - r);
        int32_t dy_int = py + (v_idx - r);
        int64_t patch[9];

        if (u_idx > 0 && u_idx < 2 * r && v_idx > 0 && v_idx < 2 * r) {
            for (int32_t dy2 = -1; dy2 <= 1; ++dy2) {
                for (int32_t dx2 = -1; dx2 <= 1; ++dx2) {
                    patch[(dy2 + 1) * 3 + (dx2 + 1)] = surface[(v_idx + dy2) * side + (u_idx + dx2)];
                }
            }
        } else {
            t->recenter_frames++;
            for (int32_t dy2 = -1; dy2 <= 1; ++dy2) {
                for (int32_t dx2 = -1; dx2 <= 1; ++dx2) {
                    int32_t sv = v_idx + dy2;
                    int32_t su = u_idx + dx2;
                    if (sv >= 0 && sv <= 2 * r && su >= 0 && su <= 2 * r) {
                        patch[(dy2 + 1) * 3 + (dx2 + 1)] = surface[sv * side + su];
                    } else {
                        patch[(dy2 + 1) * 3 + (dx2 + 1)] = eval_cov_fixed_q8(
                            t, t->ref_feat, t->cur_feat, dx_int + dx2, dy_int + dy2, false);
                        t->frame_recenter_evals++;
                    }
                }
            }
            maybe_hill_climb_patch(t, patch, &dx_int, &dy_int, false);
        }

        TogSubpelOut sp = tog_subpel_eval_ex(
            patch, t->cfg.subpixel_mode, t->subpel_bit,
            t->cfg.subpel_clamp63, t->cfg.subpel_den_damp_q12);
        if (sp.abs_det_or_den > t->max_subpel_det) t->max_subpel_det = sp.abs_det_or_den;
        t->overflow_count += (uint32_t)sp.ovf_cnt;
        if (sp.used_fallback_1d) t->subpel_fallback_1d_count++;

        int q_shift = 8 - t->subpel_bit;
        dx_q8  = ((dx_int << t->subpel_bit) + sp.dx_q) << q_shift;
        dy_q8  = ((dy_int << t->subpel_bit) + sp.dy_q) << q_shift;
        fdx_q8 = dx_q8 - t->last_dx_q8;
        fdy_q8 = dy_q8 - t->last_dy_q8;
        update_velocity_fixed(t, fdx_q8, fdy_q8, false);

        t->global_x_q8 += fdx_q8;
        t->global_y_q8 += fdy_q8;
        t->last_dx_q8   = dx_q8;
        t->last_dy_q8   = dy_q8;

        int64_t dist2_q16 = (int64_t)t->last_dx_q8 * t->last_dx_q8 + (int64_t)t->last_dy_q8 * t->last_dy_q8;
        if ((dist2_q16 >= t->kf_d2_q16 && squal_int >= 1) || (dist2_q16 >= t->max_d2_q16)) {
            memcpy(t->ref_feat, t->cur_feat, feat_bytes);
            t->ref_idx    = frame_idx;
            t->last_dx_q8 = 0;
            t->last_dy_q8 = 0;
            t->keyframe_updates++;
            kf_updated = true;
        }

        if (update_auto_surface_fsm(t, raw_ptr, roi_w, roi_h, raw_stride, frame_idx, cur_raw_var_q8)) {
            kf_updated = true;
        }
    }

    int32_t frame_evals = (side * side) + t->frame_recenter_evals + t->frame_csbc_scan_evals;
    if (frame_evals > t->max_corr_evals_per_frame) {
        t->max_corr_evals_per_frame = frame_evals;
    }

    int32_t out_dx_q8 = fdx_q8, out_dy_q8 = fdy_q8;
    tog_postproc_process(&t->post_proc, fdx_q8, fdy_q8, t->vx_q8, t->vy_q8, &out_dx_q8, &out_dy_q8);
    t->out_global_x_q8 += out_dx_q8;
    t->out_global_y_q8 += out_dy_q8;

    if (out_res) {
        out_res->frame_idx       = frame_idx;
        out_res->out_dx_q8       = out_dx_q8;
        out_res->out_dy_q8       = out_dy_q8;
        out_res->raw_dx_q8       = fdx_q8;
        out_res->raw_dy_q8       = fdy_q8;
        out_res->out_global_x_q8 = t->out_global_x_q8;
        out_res->out_global_y_q8 = t->out_global_y_q8;
        out_res->best_score      = (int32_t)best_score;
        out_res->squal_int       = squal_int;
        out_res->ref_idx         = t->ref_idx;
        out_res->kf_updated      = kf_updated;
        out_res->is_coasting     = is_coasting;
        out_res->active_surface  = t->active_surface;
        out_res->csbc_state      = t->csbc_state;
    }
    return true;
}

bool tog_tracker_eval_sleep_1pt(
    TogTracker *t, const int16_t *raw_ptr, int roi_w, int roi_h, int raw_stride,
    bool sync_ref,
    int32_t *out_raw_var_q8, int32_t *out_cov00_q8,
    int32_t *out_bs00_q8, int32_t *out_th_coast_var_q8)
{
    if (!t || !raw_ptr || roi_w <= 6 || roi_h <= 6 || roi_w > TOG_MAX_ROI_W || roi_h > TOG_MAX_ROI_H) {
        return false;
    }
    int32_t fw = 0, fh = 0, sat_cnt = 0;
    preprocess_frame(t, raw_ptr, roi_w, roi_h, raw_stride, t->cur_feat, &fw, &fh, &sat_cnt);
    if (fw <= 0 || fh <= 0) return false;

    if (sync_ref) {
        const size_t feat_bytes = (size_t)(fw * fh) * sizeof(int16_t);
        t->feat_w = fw;
        t->feat_h = fh;
        memcpy(t->ref_feat, t->cur_feat, feat_bytes);
        t->has_ref    = true;
        t->last_dx_q8 = 0;
        t->last_dy_q8 = 0;
    }

    int32_t raw_var = (int32_t)eval_cov_fixed_q8(t, t->cur_feat, t->cur_feat, 0, 0, false);
    int32_t cov00   = (t->has_ref && t->feat_w == fw && t->feat_h == fh)
                        ? (int32_t)eval_cov_fixed_q8(t, t->ref_feat, t->cur_feat, 0, 0, false)
                        : raw_var;

    if (out_raw_var_q8)      *out_raw_var_q8      = raw_var;
    if (out_cov00_q8)        *out_cov00_q8        = cov00;
    if (out_bs00_q8)         *out_bs00_q8         = t->has_bs_table ? t->csbc_bs00_q8 : 0;
    if (out_th_coast_var_q8) *out_th_coast_var_q8 = t->has_bs_table ? t->th_coast_var_q8 : 16;
    return true;
}

bool tog_load_bs_csv(const char *csv_path, int32_t *out_bs_q8, int32_t *out_max_lag) {
    if (!csv_path || !out_bs_q8) return false;
    FILE *fp = fopen(csv_path, "r");
    if (!fp) return false;

    int32_t vals[TOG_MAX_CSBC_GRID];
    int32_t count = 0;
    char line[1024];
    while (fgets(line, (int)sizeof(line), fp) && count < TOG_MAX_CSBC_GRID) {
        char *p = line;
        while (*p && count < TOG_MAX_CSBC_GRID) {
            while (*p == ' ' || *p == '\t' || *p == ',' || *p == '\r' || *p == '\n') p++;
            if (!*p || *p == '#') break;
            char *end = NULL;
            long v = strtol(p, &end, 10);
            if (end == p) {
                /* Skip header line */
                break;
            }
            vals[count++] = (int32_t)v;
            p = end;
        }
    }
    fclose(fp);

    int32_t side = 1;
    while (side * side < count) side += 2;
    if (side * side != count || (side - 1) / 2 > TOG_MAX_CSBC_LAG) {
        return false;
    }
    memcpy(out_bs_q8, vals, sizeof(int32_t) * (size_t)count);
    if (out_max_lag) *out_max_lag = (side - 1) / 2;
    return true;
}
