/*
 * ==============================================================================
 * ToG Standalone DLL - Pure C99 3-Tier LoD Lift-off Detector Implementation
 * ==============================================================================
 */

#include "tog_lift.h"
#include <string.h>

static inline int32_t i32_abs(int32_t v) { return (v < 0) ? -v : v; }
static inline int32_t i32_clamp(int32_t v, int32_t lo, int32_t hi) {
    return (v < lo) ? lo : ((v > hi) ? hi : v);
}

static int32_t compute_zone_mean8(
    const int16_t *roi, int32_t rw, int32_t rh, int32_t stride, int bd_shift,
    int32_t zx0, int32_t zy0, int32_t zw, int32_t zh)
{
    if (zw <= 0 || zh <= 0 || rw <= 0 || rh <= 0) return 0;
    int32_t x0 = i32_clamp(zx0, 0, rw - 1);
    int32_t y0 = i32_clamp(zy0, 0, rh - 1);
    int32_t w = zw;
    int32_t h = zh;
    if (x0 + w > rw) w = rw - x0;
    if (y0 + h > rh) h = rh - y0;
    if (w <= 0 || h <= 0) return 0;

    int64_t sum = 0;
    for (int32_t y = y0; y < y0 + h; ++y) {
        const int16_t *r = roi + y * stride;
        for (int32_t x = x0; x < x0 + w; ++x) {
            int32_t p8 = ((int32_t)r[x]) >> bd_shift;
            if (p8 < 0) p8 = 0;
            if (p8 > 255) p8 = 255;
            sum += p8;
        }
    }
    int32_t cnt = w * h;
    return (cnt > 0) ? (int32_t)((sum + (cnt >> 1)) / cnt) : 0;
}

void tog_lift_config_defaults(TogLiftConfig *cfg) {
    if (!cfg) return;
    memset(cfg, 0, sizeof(*cfg));
    cfg->lift_mode          = 0;
    cfg->super_low_enable   = 1;
    cfg->super_low_y_thd0   = 8;
    cfg->super_low_y_thd1   = 16;
    cfg->super_low_diff_thd = 4;

    cfg->near_x0 = 4; cfg->near_y0 = 0;  cfg->near_w = 28; cfg->near_h = 2;
    cfg->far_x0  = 4; cfg->far_y0  = 34; cfg->far_w  = 28; cfg->far_h  = 2;

    cfg->lod_thd_iq[0] = 40; cfg->lod_thd_iq[1] = 20; cfg->lod_thd_iq[2] = 15;
    cfg->lod_thd_iq[3] = 45; cfg->lod_thd_iq[4] = 25; cfg->lod_thd_iq[5] = 20;

    cfg->lod_thd_y_mean_in  = 70;
    cfg->lod_thd_y_mean_out = 75;
    cfg->lod_diff_max_in    = 20;
    cfg->lod_diff_max_out   = 25;
    cfg->lod_diff_zone_in   = 20;
    cfg->lod_diff_zone_out  = 15;
    cfg->lock_in_count      = 2;
    cfg->escape_count       = 2;
}

void tog_lift_init(TogLiftDetector *ld, const TogLiftConfig *cfg) {
    if (!ld) return;
    memset(ld, 0, sizeof(*ld));
    if (cfg) ld->cfg = *cfg;
    else     tog_lift_config_defaults(&ld->cfg);
}

bool tog_lift_step(
    TogLiftDetector *ld,
    const int16_t *roi_ptr, int32_t roi_w, int32_t roi_h, int32_t stride,
    int32_t bit_depth, int32_t y_mean8, int32_t y_max8, int32_t iq_metric)
{
    if (!ld || !roi_ptr) return false;

    int bd_shift = (bit_depth > 8) ? (bit_depth - 8) : 0;
    int32_t eff_far_y0 = ld->cfg.far_y0;
    int32_t eff_near_w = ld->cfg.near_w;
    int32_t eff_far_w  = ld->cfg.far_w;
    /* Auto-adapt default 36x36 near/far zones when running on Leo 40x40 ROI */
    if (roi_h > 36 && eff_far_y0 == 34 && ld->cfg.far_h == 2) {
        eff_far_y0 = roi_h - ld->cfg.far_h;
    }
    if (roi_w > 36 && eff_near_w == 28 && ld->cfg.near_x0 == 4) {
        eff_near_w = roi_w - 8;
    }
    if (roi_w > 36 && eff_far_w == 28 && ld->cfg.far_x0 == 4) {
        eff_far_w = roi_w - 8;
    }
    ld->y_near_mean8   = compute_zone_mean8(
        roi_ptr, roi_w, roi_h, stride, bd_shift,
        ld->cfg.near_x0, ld->cfg.near_y0, eff_near_w, ld->cfg.near_h);
    ld->y_far_mean8    = compute_zone_mean8(
        roi_ptr, roi_w, roi_h, stride, bd_shift,
        ld->cfg.far_x0, eff_far_y0, eff_far_w, ld->cfg.far_h);
    ld->last_iq_metric = iq_metric;

    /* 1. Immediate super-low luminance cutoff (airborne/dark sensor) */
    if (ld->cfg.super_low_enable) {
        int32_t diff_mm = y_max8 - y_mean8;
        if ((y_mean8 < ld->cfg.super_low_y_thd0 && y_max8 < ld->cfg.super_low_y_thd0) ||
            (y_mean8 < ld->cfg.super_low_y_thd1 && diff_mm <= ld->cfg.super_low_diff_thd)) {
            ld->is_lifted = true;
            ld->enter_cnt = 0;
            ld->exit_cnt  = 0;
            return true;
        }
    }

    if (ld->cfg.lift_mode == 0) {
        ld->is_lifted = false;
        return false;
    }

    /*
     * 2. 3-tier LoD decision:
     *    - High contrast (yMax-yMean > diff_max): definite surface contact (not lifted).
     *    - Otherwise check 3 IQ tiers combined with yMean & optical near/far zone gradient:
     *        * Very low IQ (< iq_low) and dim (yMean < y_thd) => lifted
     *        * Medium-low IQ (< iq_med) and strong near/far gradient (> diff_zone) => lifted
     *        * Extreme near/far gradient (> diff_zone * 2) with IQ < iq_high => lifted
     */
    int32_t diff_mm   = y_max8 - y_mean8;
    int32_t diff_zone = i32_abs(ld->y_far_mean8 - ld->y_near_mean8);

    if (!ld->is_lifted) {
        int32_t iq_h = ld->cfg.lod_thd_iq[0];
        int32_t iq_m = ld->cfg.lod_thd_iq[1];
        int32_t iq_l = ld->cfg.lod_thd_iq[2];

        bool strong_contrast = (diff_mm > ld->cfg.lod_diff_max_in);
        bool cond_lift = false;
        if (!strong_contrast) {
            if (y_mean8 < ld->cfg.lod_thd_y_mean_in && iq_metric < iq_l) {
                cond_lift = true;
            } else if (diff_zone > ld->cfg.lod_diff_zone_in && iq_metric < iq_m) {
                cond_lift = true;
            } else if (ld->cfg.lift_mode >= 3 && diff_zone > (ld->cfg.lod_diff_zone_in << 1) && iq_metric < iq_h) {
                cond_lift = true;
            }
        }

        if (cond_lift) {
            ld->enter_cnt++;
            if (ld->enter_cnt >= (ld->cfg.lock_in_count > 0 ? ld->cfg.lock_in_count : 1)) {
                ld->is_lifted = true;
                ld->enter_cnt = 0;
                ld->exit_cnt  = 0;
            }
        } else {
            ld->enter_cnt = 0;
        }
    } else {
        int32_t iq_h = ld->cfg.lod_thd_iq[3];
        int32_t iq_m = ld->cfg.lod_thd_iq[4];
        int32_t iq_l = ld->cfg.lod_thd_iq[5];

        bool cond_land = (diff_mm > ld->cfg.lod_diff_max_out) ||
                         (iq_metric >= iq_h) ||
                         (y_mean8 >= ld->cfg.lod_thd_y_mean_out && iq_metric >= iq_l && diff_zone <= ld->cfg.lod_diff_zone_out) ||
                         (iq_metric >= iq_m && diff_zone <= ld->cfg.lod_diff_zone_out);
        if (cond_land) {
            ld->exit_cnt++;
            if (ld->exit_cnt >= (ld->cfg.escape_count > 0 ? ld->cfg.escape_count : 1)) {
                ld->is_lifted = false;
                ld->enter_cnt = 0;
                ld->exit_cnt  = 0;
            }
        } else {
            ld->exit_cnt = 0;
        }
    }

    return ld->is_lifted;
}
