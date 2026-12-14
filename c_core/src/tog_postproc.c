/*
 * ==============================================================================
 * ToG Tracker C99 Core - Output Post-Processor (SupJtr + Hysteresis)
 * ==============================================================================
 * Bit-exact port of OutputPostProcessor in fixed_point_core.py.
 */

#include "tog_tracker.h"
#include <string.h>

static inline int32_t i32_abs(int32_t v) { return (v < 0) ? -v : v; }

void tog_postproc_init(TogPostProc *pp, const TogConfig *cfg) {
    memset(pp, 0, sizeof(*pp));
    pp->sup_jtr_mode           = cfg->sup_jtr_mode;
    pp->sup_jtr_in_thd_q8      = cfg->sup_jtr_in_thd_q8;
    pp->sup_jtr_out_thd_q8     = cfg->sup_jtr_out_thd_q8;
    pp->sup_jtr_in_cnt         = cfg->sup_jtr_in_count;
    pp->hyster_mode            = cfg->hyster_mode;
    pp->hyster_step_thd_q8     = cfg->hyster_step_thd_q8;
    pp->hyster_diag_min_len_q8 = cfg->hyster_diag_min_len_q8;
}

void tog_postproc_reset(TogPostProc *pp) {
    pp->rem_x_q8         = 0;
    pp->rem_y_q8         = 0;
    pp->sup_jtr_in_state = 0;
    pp->sup_jtr_cnt      = 0;
    pp->prev_sign_x      = 0;
    pp->prev_sign_y      = 0;
    pp->prev_raw_dx_q8   = 0;
    pp->prev_raw_dy_q8   = 0;
    pp->prev_out_dx_q8   = 0;
    pp->prev_out_dy_q8   = 0;
}

void tog_postproc_process(
    TogPostProc *pp, int32_t fdx_q8, int32_t fdy_q8,
    int32_t vx_q8, int32_t vy_q8, int32_t *out_dx_q8, int32_t *out_dy_q8)
{
    int32_t rx = fdx_q8;
    int32_t ry = fdy_q8;
    int32_t glitch_lim = pp->hyster_step_thd_q8 * 2;
    if (glitch_lim < 64) glitch_lim = 64;

    if (((int64_t)pp->prev_raw_dx_q8 * rx < 0 && i32_abs(rx) <= glitch_lim) ||
        ((int64_t)pp->prev_raw_dy_q8 * ry < 0 && i32_abs(ry) <= glitch_lim)) {
        pp->reversal_glitches_before++;
    }
    if (rx != 0) pp->prev_raw_dx_q8 = rx;
    if (ry != 0) pp->prev_raw_dy_q8 = ry;

    if (pp->sup_jtr_mode == 0 && pp->hyster_mode == 0) {
        if (((int64_t)pp->prev_out_dx_q8 * rx < 0 && i32_abs(rx) <= glitch_lim) ||
            ((int64_t)pp->prev_out_dy_q8 * ry < 0 && i32_abs(ry) <= glitch_lim)) {
            pp->reversal_glitches_after++;
        }
        if (rx != 0) pp->prev_out_dx_q8 = rx;
        if (ry != 0) pp->prev_out_dy_q8 = ry;
        *out_dx_q8 = rx;
        *out_dy_q8 = ry;
        return;
    }

    int32_t acc_x = pp->rem_x_q8 + rx;
    int32_t acc_y = pp->rem_y_q8 + ry;
    int32_t out_x = acc_x;
    int32_t out_y = acc_y;
    bool suppressed = false;

    if (pp->sup_jtr_mode == 1) {
        int32_t dist = i32_abs(acc_x) + i32_abs(acc_y);
        if (pp->sup_jtr_in_state) {
            if (dist > pp->sup_jtr_out_thd_q8) {
                pp->sup_jtr_in_state = 0;
                pp->sup_jtr_cnt = 0;
            }
        } else {
            if (dist < pp->sup_jtr_in_thd_q8) {
                pp->sup_jtr_cnt++;
                if (pp->sup_jtr_cnt > pp->sup_jtr_in_cnt) {
                    pp->sup_jtr_in_state = 1;
                    pp->sup_jtr_cnt = 0;
                }
            } else {
                pp->sup_jtr_cnt = 0;
            }
        }
        if (pp->sup_jtr_in_state) {
            out_x = 0;
            out_y = 0;
            pp->jtr_suppressed_frames++;
            suppressed = true;
        }
    }

    if (!suppressed && (pp->hyster_mode == 1 || pp->hyster_mode == 2)) {
        int32_t csx = (acc_x < 0) ? -1 : ((acc_x > 0) ? 1 : 0);
        int32_t csy = (acc_y < 0) ? -1 : ((acc_y > 0) ? 1 : 0);
        int32_t thd = pp->hyster_step_thd_q8;
        bool sync_out = false;
        if (pp->hyster_mode == 2) {
            int32_t lx = i32_abs(vx_q8);
            int32_t ly = i32_abs(vy_q8);
            int32_t ml = pp->hyster_diag_min_len_q8;
            bool is_diag = (lx <= ml && ly <= ml) ||
                           ((lx > ly) ? (lx <= (ly << 1)) : (ly <= (lx << 1)));
            int32_t thd2 = is_diag ? (thd >> 1) : thd;
            sync_out = (i32_abs(acc_x) >= thd && i32_abs(acc_y) >= thd2) ||
                       (i32_abs(acc_y) >= thd && i32_abs(acc_x) >= thd2);
        }

        if (sync_out) {
            out_x = acc_x;
            out_y = acc_y;
        } else {
            out_x = (pp->prev_sign_x * csx > 0 || i32_abs(acc_x) >= thd) ? acc_x : 0;
            out_y = (pp->prev_sign_y * csy > 0 || i32_abs(acc_y) >= thd) ? acc_y : 0;
        }

        if ((out_x == 0 && acc_x != 0) || (out_y == 0 && acc_y != 0)) {
            pp->hyster_held_frames++;
        }
    }

    pp->rem_x_q8 = acc_x - out_x;
    pp->rem_y_q8 = acc_y - out_y;
    if (out_x != 0) pp->prev_sign_x = (out_x < 0) ? -1 : 1;
    if (out_y != 0) pp->prev_sign_y = (out_y < 0) ? -1 : 1;

    if (((int64_t)pp->prev_out_dx_q8 * out_x < 0 && i32_abs(out_x) <= glitch_lim) ||
        ((int64_t)pp->prev_out_dy_q8 * out_y < 0 && i32_abs(out_y) <= glitch_lim)) {
        pp->reversal_glitches_after++;
    }
    if (out_x != 0) pp->prev_out_dx_q8 = out_x;
    if (out_y != 0) pp->prev_out_dy_q8 = out_y;

    *out_dx_q8 = out_x;
    *out_dy_q8 = out_y;
}
