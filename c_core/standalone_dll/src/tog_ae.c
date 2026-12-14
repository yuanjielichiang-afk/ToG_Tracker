/*
 * ==============================================================================
 * ToG Standalone DLL - Pure C99 Hardware AE/AG Controller Implementation
 * ==============================================================================
 */

#include "tog_ae.h"
#include <string.h>

static inline int32_t i32_clamp(int32_t v, int32_t lo, int32_t hi) {
    return (v < lo) ? lo : ((v > hi) ? hi : v);
}

static inline int32_t i32_abs(int32_t v) { return (v < 0) ? -v : v; }

void tog_ae_config_defaults(TogAeConfig *cfg) {
    if (!cfg) return;
    memset(cfg, 0, sizeof(*cfg));
    cfg->enable        = 0;
    cfg->win_x0        = 4;
    cfg->win_y0        = 4;
    cfg->win_w         = 28;
    cfg->win_h         = 28;
    cfg->y_target      = 90;
    cfg->y_margin_in   = 15;
    cfg->y_margin_out  = 20;
    cfg->ae_stage_init = 20;
    cfg->ae_stage_min  = 3;
    cfg->ae_stage_max  = 50;
    cfg->ag_stage_init = 0;
    cfg->ag_stage_min  = 0;
    cfg->ag_stage_max  = 4;
    cfg->check_period  = 2;
}

void tog_ae_init(
    TogAeController *ae, const TogAeConfig *cfg,
    TogWriteExpoCb wr_expo, TogWriteGainCb wr_gain,
    TogReadExpoCb rd_expo, TogReadGainCb rd_gain)
{
    if (!ae) return;
    memset(ae, 0, sizeof(*ae));
    if (cfg) ae->cfg = *cfg;
    else     tog_ae_config_defaults(&ae->cfg);

    ae->wr_expo  = wr_expo;
    ae->wr_gain  = wr_gain;
    ae->rd_expo  = rd_expo;
    ae->rd_gain  = rd_gain;
    ae->expo_idx = i32_clamp(ae->cfg.ae_stage_init, ae->cfg.ae_stage_min, ae->cfg.ae_stage_max);
    ae->gain_idx = i32_clamp(ae->cfg.ag_stage_init, ae->cfg.ag_stage_min, ae->cfg.ag_stage_max);
    ae->locked   = false;

    if (ae->cfg.enable) {
        if (ae->wr_expo) ae->wr_expo(ae->expo_idx);
        if (ae->wr_gain) ae->wr_gain(ae->gain_idx);
    }
}

void tog_ae_step(
    TogAeController *ae,
    const int16_t *roi_ptr, int32_t roi_w, int32_t roi_h, int32_t stride,
    int32_t bit_depth, int32_t sw_sim_ae_idx)
{
    if (!ae || !roi_ptr || roi_w <= 0 || roi_h <= 0) return;

    int32_t x0 = i32_clamp(ae->cfg.win_x0, 0, roi_w - 1);
    int32_t y0 = i32_clamp(ae->cfg.win_y0, 0, roi_h - 1);
    int32_t w  = (ae->cfg.win_w > 0) ? ae->cfg.win_w : roi_w;
    int32_t h  = (ae->cfg.win_h > 0) ? ae->cfg.win_h : roi_h;
    if (x0 + w > roi_w) w = roi_w - x0;
    if (y0 + h > roi_h) h = roi_h - y0;
    if (w <= 0 || h <= 0) {
        x0 = 0; y0 = 0; w = roi_w; h = roi_h;
    }

    int bd_shift = (bit_depth > 8) ? (bit_depth - 8) : 0;
    int64_t sum = 0;
    int32_t ymax = 0;
    int32_t ymin = 255;

    for (int32_t y = y0; y < y0 + h; ++y) {
        const int16_t *row = roi_ptr + y * stride;
        for (int32_t x = x0; x < x0 + w; ++x) {
            int32_t p8 = ((int32_t)row[x]) >> bd_shift;
            if (p8 < 0) p8 = 0;
            if (p8 > 255) p8 = 255;
            sum += p8;
            if (p8 > ymax) ymax = p8;
            if (p8 < ymin) ymin = p8;
        }
    }

    int32_t cnt = w * h;
    int32_t y_mean8 = (cnt > 0) ? (int32_t)((sum + (cnt >> 1)) / cnt) : 0;
    ae->last_y_mean8 = y_mean8;
    ae->last_y_max8  = ymax;
    ae->last_y_min8  = ymin;
    ae->frame_cnt++;

    if (ae->sw_sim_enable) {
        ae->expo_idx = sw_sim_ae_idx;
    }

    if (!ae->cfg.enable || (!ae->wr_expo && !ae->wr_gain)) {
        return;
    }

    int32_t diff = ae->cfg.y_target - y_mean8;
    int32_t abs_diff = i32_abs(diff);

    /* Hysteresis lock-in / lock-out */
    if (ae->locked) {
        if (abs_diff > ae->cfg.y_margin_out) {
            ae->locked = false;
        } else {
            return;
        }
    } else if (abs_diff <= ae->cfg.y_margin_in) {
        ae->locked = true;
        return;
    }

    /* Rate limiting */
    int32_t period = (abs_diff > 20) ? 1 : ((ae->cfg.check_period > 0) ? ae->cfg.check_period : 1);
    if ((ae->frame_cnt % period) != 0) {
        return;
    }

    /* Adaptive step size by luminance error magnitude */
    int32_t step = 1;
    if (abs_diff > 40)      step = 4;
    else if (abs_diff > 20) step = 3;
    else if (abs_diff > 10) step = 2;

    if (diff > 0) {
        /* Too dark: increase exposure first, then analog gain */
        if (ae->expo_idx < ae->cfg.ae_stage_max && ae->wr_expo) {
            ae->expo_idx = i32_clamp(ae->expo_idx + step, ae->cfg.ae_stage_min, ae->cfg.ae_stage_max);
            ae->wr_expo(ae->expo_idx);
        } else if (ae->gain_idx < ae->cfg.ag_stage_max && ae->wr_gain) {
            ae->gain_idx = i32_clamp(ae->gain_idx + 1, ae->cfg.ag_stage_min, ae->cfg.ag_stage_max);
            ae->wr_gain(ae->gain_idx);
        }
    } else if (diff < 0) {
        /* Too bright: decrease analog gain first, then exposure */
        if (ae->gain_idx > ae->cfg.ag_stage_min && ae->wr_gain) {
            ae->gain_idx = i32_clamp(ae->gain_idx - 1, ae->cfg.ag_stage_min, ae->cfg.ag_stage_max);
            ae->wr_gain(ae->gain_idx);
        } else if (ae->expo_idx > ae->cfg.ae_stage_min && ae->wr_expo) {
            ae->expo_idx = i32_clamp(ae->expo_idx - step, ae->cfg.ae_stage_min, ae->cfg.ae_stage_max);
            ae->wr_expo(ae->expo_idx);
        }
    }
}

bool tog_ae_set_sw_sim(
    TogAeController *ae,
    int32_t y_target, int32_t y_mrg_in, int32_t min_idx, int32_t max_idx,
    int32_t x0, int32_t y0, int32_t w, int32_t h)
{
    if (!ae) return false;
    ae->cfg.y_target     = y_target;
    ae->cfg.y_margin_in  = y_mrg_in;
    ae->cfg.ae_stage_min = min_idx;
    ae->cfg.ae_stage_max = max_idx;
    ae->cfg.win_x0       = x0;
    ae->cfg.win_y0       = y0;
    ae->cfg.win_w        = w;
    ae->cfg.win_h        = h;
    ae->sw_sim_enable    = true;
    return true;
}

void tog_ae_disable_sw_sim(TogAeController *ae) {
    if (!ae) return;
    ae->sw_sim_enable = false;
}
