/*
 * ==============================================================================
 * ToG Tracker C99 Core - Unified DLL Bridge Implementation
 * ==============================================================================
 */

#include "tog_bridge.h"
#include <string.h>

bool tog_bridge_init(
    TogBridge *b,
    const char *tog_cfg_path,
    int32_t valid_x0, int32_t valid_y0, int32_t valid_w, int32_t valid_h,
    int32_t raw_shrink_bit,
    int32_t cpi_x, int32_t cpi_y,
    int32_t raw_subpel_bit)
{
    if (!b) return false;
    memset(b, 0, sizeof(*b));

    tog_config_set_defaults(&b->cfg);
    if (tog_cfg_path && tog_cfg_path[0]) {
        tog_config_load_file(&b->cfg, tog_cfg_path);
    }

    /*
     * ROI precedence:
     *   1. Explicit non-zero ValidRegion from host optmouse.cfg
     *   2. Explicit non-zero ValidRegion from tog_tracker.cfg
     *   3. Auto-detect at first frame: 64x64 => Leo (12, 12, 40, 40), else full frame
     */
    if (valid_w > 0 && valid_h > 0) {
        b->valid_x0 = valid_x0;
        b->valid_y0 = valid_y0;
        b->valid_w  = valid_w;
        b->valid_h  = valid_h;
    } else if (b->cfg.valid_w > 0 && b->cfg.valid_h > 0) {
        b->valid_x0 = b->cfg.valid_x0;
        b->valid_y0 = b->cfg.valid_y0;
        b->valid_w  = b->cfg.valid_w;
        b->valid_h  = b->cfg.valid_h;
    } else {
        b->valid_x0 = 0;
        b->valid_y0 = 0;
        b->valid_w  = 0;
        b->valid_h  = 0;
    }

    b->raw_shrink_bit = (raw_shrink_bit > 0) ? raw_shrink_bit : b->cfg.raw_shrink_bit;
    if (b->raw_shrink_bit < 0) b->raw_shrink_bit = 0;

    tog_tracker_init(&b->tracker, &b->cfg, NULL, 0);
    tog_cpi_init(&b->cpi, &b->cfg, cpi_x, cpi_y, raw_subpel_bit);
    b->frame_idx   = 0;
    b->initialized = true;
    return true;
}

void tog_bridge_set_cpi(TogBridge *b, int32_t cpi_x, int32_t cpi_y) {
    if (!b || !b->initialized) return;
    tog_cpi_set_cpi(&b->cpi, cpi_x, cpi_y);
}

void tog_bridge_set_filter(TogBridge *b, TogFilterType flt) {
    if (!b || !b->initialized) return;
    b->cfg.filter_type            = flt;
    b->tracker.cfg.filter_type    = flt;
    b->tracker.active_filter      = flt;
    if (flt != TOG_FILTER_CORNER3X3) {
        b->tracker.glass_filter_type = flt;
    }
    /* Reset reference frame safely because feature dimensions may change across filters */
    tog_tracker_on_lift_land(&b->tracker);
}

void tog_bridge_set_subpixel(TogBridge *b, TogSubpixelMode mode) {
    if (!b || !b->initialized) return;
    b->cfg.subpixel_mode         = mode;
    b->tracker.cfg.subpixel_mode = mode;
}

void tog_bridge_on_lift(TogBridge *b) {
    if (!b || !b->initialized) return;
    tog_tracker_on_lift_land(&b->tracker);
    tog_cpi_reset_remainders(&b->cpi);
}

void tog_bridge_on_sleep_wake(TogBridge *b, bool deep_sleep) {
    if (!b || !b->initialized) return;
    tog_tracker_on_sleep_wake(&b->tracker, deep_sleep);
    tog_cpi_reset_remainders(&b->cpi);
}

static bool prepare_roi(
    TogBridge *b,
    const int16_t *frame_ptr, int32_t full_w, int32_t full_h, int32_t stride,
    const int16_t **out_roi_ptr, int32_t *out_rw, int32_t *out_rh, int32_t *out_roi_stride)
{
    if (!b || !b->initialized || !frame_ptr || full_w <= 0 || full_h <= 0 || stride < full_w) {
        return false;
    }

    /* Resolve ROI: 64x64 with unspecified ROI automatically uses Leo (12, 12, 40, 40) */
    int32_t rx0 = b->valid_x0;
    int32_t ry0 = b->valid_y0;
    int32_t rw  = b->valid_w;
    int32_t rh  = b->valid_h;

    if (rw <= 0 || rh <= 0) {
        if (full_w == 64 && full_h == 64) {
            rx0 = 12; ry0 = 12; rw = 40; rh = 40;
        } else {
            rx0 = 0;  ry0 = 0;  rw = full_w; rh = full_h;
        }
    }

    /* Clamp ROI safely inside frame bounds and TOG_MAX_ROI */
    if (rx0 < 0) rx0 = 0;
    if (ry0 < 0) ry0 = 0;
    if (rx0 + rw > full_w) rw = full_w - rx0;
    if (ry0 + rh > full_h) rh = full_h - ry0;
    if (rw > TOG_MAX_ROI_W) rw = TOG_MAX_ROI_W;
    if (rh > TOG_MAX_ROI_H) rh = TOG_MAX_ROI_H;
    if (rw <= 6 || rh <= 6) return false;

    const int16_t *roi_ptr = frame_ptr + ry0 * stride + rx0;
    int32_t roi_stride = stride;

    if (b->raw_shrink_bit > 0) {
        const int sh = b->raw_shrink_bit;
        for (int32_t y = 0; y < rh; ++y) {
            const int16_t *src = roi_ptr + y * stride;
            int16_t *dst = b->roi_buf + y * rw;
            for (int32_t x = 0; x < rw; ++x) {
                dst[x] = (int16_t)(src[x] >> sh);
            }
        }
        roi_ptr = b->roi_buf;
        roi_stride = rw;
    }

    *out_roi_ptr    = roi_ptr;
    *out_rw         = rw;
    *out_rh         = rh;
    *out_roi_stride = roi_stride;
    return true;
}

bool tog_bridge_eval_sleep_1pt(
    TogBridge *b,
    const int16_t *frame_ptr, int32_t full_w, int32_t full_h, int32_t stride,
    bool sync_ref,
    const int16_t **out_roi_ptr, int32_t *out_rw, int32_t *out_rh, int32_t *out_roi_stride,
    int32_t *out_raw_var_q8, int32_t *out_cov00_q8,
    int32_t *out_bs00_q8, int32_t *out_th_coast_var_q8)
{
    const int16_t *roi_ptr = NULL;
    int32_t rw = 0, rh = 0, roi_stride = 0;
    if (!prepare_roi(b, frame_ptr, full_w, full_h, stride, &roi_ptr, &rw, &rh, &roi_stride)) {
        return false;
    }
    if (out_roi_ptr)    *out_roi_ptr    = roi_ptr;
    if (out_rw)         *out_rw         = rw;
    if (out_rh)         *out_rh         = rh;
    if (out_roi_stride) *out_roi_stride = roi_stride;
    return tog_tracker_eval_sleep_1pt(
        &b->tracker, roi_ptr, rw, rh, roi_stride, sync_ref,
        out_raw_var_q8, out_cov00_q8, out_bs00_q8, out_th_coast_var_q8);
}

bool tog_bridge_step(
    TogBridge *b,
    const int16_t *frame_ptr, int32_t full_w, int32_t full_h, int32_t stride,
    bool is_lifted,
    TogBridgeOutput *out)
{
    if (!b || !b->initialized || !frame_ptr || full_w <= 0 || full_h <= 0 || stride < full_w) {
        return false;
    }

    if (out) memset(out, 0, sizeof(*out));

    if (is_lifted) {
        tog_tracker_on_lift_land(&b->tracker);
        tog_cpi_reset_remainders(&b->cpi);
        if (out) {
            out->active_surface = b->tracker.active_surface;
            out->csbc_state     = b->tracker.csbc_state;
            out->csbc_updates   = b->tracker.csbc_updates;
            out->ae_scale_q8    = b->tracker.frame_ae_scale_q8;
            out->overflow_count = b->tracker.overflow_count;
        }
        return true;
    }

    const int16_t *roi_ptr = NULL;
    int32_t rw = 0, rh = 0, roi_stride = 0;
    if (!prepare_roi(b, frame_ptr, full_w, full_h, stride, &roi_ptr, &rw, &rh, &roi_stride)) {
        return false;
    }

    TogStepResult step_res;
    if (!tog_tracker_step(&b->tracker, roi_ptr, rw, rh, roi_stride, b->frame_idx, &step_res)) {
        return false;
    }
    b->frame_idx++;

    int32_t count_x = 0, count_y = 0;
    tog_cpi_scale(&b->cpi, step_res.out_dx_q8, step_res.out_dy_q8, &count_x, &count_y);

    if (out) {
        out->delta_x        = count_x;
        out->delta_y        = count_y;
        out->raw_dx_q8      = step_res.out_dx_q8;
        out->raw_dy_q8      = step_res.out_dy_q8;
        out->best_score     = step_res.best_score;
        out->squal_int      = step_res.squal_int;
        out->kf_updated     = step_res.kf_updated;
        out->is_coasting    = step_res.is_coasting;
        out->active_surface = step_res.active_surface;
        out->csbc_state     = step_res.csbc_state;
        out->csbc_updates   = b->tracker.csbc_updates;
        out->ae_scale_q8    = b->tracker.frame_ae_scale_q8;
        out->overflow_count = b->tracker.overflow_count;
    }
    return true;
}
