/*
 * ==============================================================================
 * ToG Standalone DLL - Pure C99 Multi-Stage Power / Sleep State Machine
 * ==============================================================================
 * Supports:
 *   - Run0..3 dynamic rate scaling (div 1, 2, 4, 8) with HoldOn hysteresis
 *   - Sleep1..3 polling dividers (div 16, 64, 256)
 *   - CSBC-aware 1-point (0,0) + 64-pt raw SAD wakeup (avoids glass Sleep-Lock)
 */

#include "tog_power.h"
#include <string.h>

static inline int32_t i32_abs(int32_t v) { return (v < 0) ? -v : v; }

void tog_power_config_defaults(TogPowerConfig *cfg) {
    if (!cfg) return;
    memset(cfg, 0, sizeof(*cfg));
    cfg->enable              = 0; /* Off by default unless SleepEnable : 1 */
    cfg->run_to_sleep1_ms    = 256;
    cfg->sleep1_to_sleep2_ms = 30000;
    cfg->sleep2_to_sleep3_ms = 120000;
    cfg->still_vel_thd_q8    = 16; /* 1/16 px/frame */
    cfg->deep_sleep_clear_bs = 0;  /* Retention Reg preserves B_S by default */
    cfg->dynamic_fps_enable  = 0;  /* Legacy continuous sampling unless DynamicFpsEnable : 1 */
    cfg->hold_on_ms          = 40;
    cfg->run_vel_thd0_q8     = 256; /* >= 1.0 px/f */
    cfg->run_vel_thd1_q8     = 64;  /* >= 0.25 px/f */
    cfg->run_vel_thd2_q8     = 16;  /* >= 1/16 px/f */
    cfg->sleep_wake_sad_q4   = 24;  /* 1.5 LSB avg diff across 64 pts */
    cfg->sleep_wake_decorr_q8 = 64; /* 0.25 Q.8 unit CSBC-excess decorrelation */
}

void tog_power_init(TogPowerManager *pm, const TogPowerConfig *cfg, int32_t frame_rate) {
    if (!pm) return;
    memset(pm, 0, sizeof(*pm));
    if (cfg) pm->cfg = *cfg;
    else     tog_power_config_defaults(&pm->cfg);

    if (pm->cfg.hold_on_ms <= 0)          pm->cfg.hold_on_ms = 40;
    if (pm->cfg.run_vel_thd0_q8 <= 0)     pm->cfg.run_vel_thd0_q8 = 256;
    if (pm->cfg.run_vel_thd1_q8 <= 0)     pm->cfg.run_vel_thd1_q8 = 64;
    if (pm->cfg.run_vel_thd2_q8 <= 0)     pm->cfg.run_vel_thd2_q8 = 16;
    if (pm->cfg.sleep_wake_sad_q4 <= 0)   pm->cfg.sleep_wake_sad_q4 = 24;
    if (pm->cfg.sleep_wake_decorr_q8 <= 0) pm->cfg.sleep_wake_decorr_q8 = 64;

    pm->frame_rate = (frame_rate > 0) ? frame_rate : 2000;
    pm->state      = TOG_PWR_RUN;
    pm->run_node   = TOG_RUN_0;

    /* Precompute frame thresholds from ms and frame_rate (minimum 1 frame) */
    int64_t f1 = ((int64_t)pm->cfg.run_to_sleep1_ms * pm->frame_rate + 500) / 1000;
    int64_t f2 = ((int64_t)pm->cfg.sleep1_to_sleep2_ms * pm->frame_rate + 500) / 1000;
    int64_t f3 = ((int64_t)pm->cfg.sleep2_to_sleep3_ms * pm->frame_rate + 500) / 1000;
    int64_t fh = ((int64_t)pm->cfg.hold_on_ms * pm->frame_rate + 500) / 1000;
    pm->sleep1_frames  = (f1 > 0) ? f1 : 1;
    pm->sleep2_frames  = pm->sleep1_frames + ((f2 > 0) ? f2 : 1);
    pm->sleep3_frames  = pm->sleep2_frames + ((f3 > 0) ? f3 : 1);
    pm->hold_on_frames = (fh > 0) ? fh : 1;
}

int32_t tog_power_get_clock_div(const TogPowerManager *pm) {
    if (!pm || !pm->cfg.enable) return 1;
    switch (pm->state) {
    case TOG_PWR_SLEEP1: return 16;
    case TOG_PWR_SLEEP2: return 64;
    case TOG_PWR_SLEEP3: return 256;
    default:
        if (!pm->cfg.dynamic_fps_enable) return 1;
        return (1 << (int)pm->run_node); /* 1, 2, 4, 8 */
    }
}

bool tog_power_should_sample(TogPowerManager *pm) {
    if (!pm) return true;
    uint64_t tick = pm->poll_tick++;
    if (!pm->cfg.enable || !pm->cfg.dynamic_fps_enable) return true;
    int32_t div = tog_power_get_clock_div(pm);
    if (div <= 1) return true;
    return (tick % (uint64_t)div) == 0;
}

void tog_power_tick_idle(TogPowerManager *pm) {
    if (!pm || !pm->cfg.enable) return;
    pm->skipped_frames++;
    pm->just_woke_light = false;
    pm->just_woke_deep  = false;

    if (pm->state == TOG_PWR_RUN) {
        pm->hold_on_cnt++;
        /* Hold just below sleep1_frames so transition into SLEEP1 occurs on a sampled frame with sleep_ref */
        if (pm->still_frames + 1 < pm->sleep1_frames) {
            pm->still_frames++;
        }
    } else {
        pm->still_frames++;
        if (pm->still_frames >= pm->sleep3_frames)      pm->state = TOG_PWR_SLEEP3;
        else if (pm->still_frames >= pm->sleep2_frames) pm->state = TOG_PWR_SLEEP2;
        else                                            pm->state = TOG_PWR_SLEEP1;
    }
}

void tog_power_tick_sleep_stay(TogPowerManager *pm) {
    if (!pm) return;
    pm->sampled_frames++;
    pm->just_woke_light = false;
    pm->just_woke_deep  = false;
    pm->still_frames++;
    if (pm->still_frames >= pm->sleep3_frames)      pm->state = TOG_PWR_SLEEP3;
    else if (pm->still_frames >= pm->sleep2_frames) pm->state = TOG_PWR_SLEEP2;
    else                                            pm->state = TOG_PWR_SLEEP1;
}

void tog_power_force_wake(TogPowerManager *pm) {
    if (!pm) return;
    if (pm->state == TOG_PWR_SLEEP3) {
        pm->just_woke_deep  = true;
        pm->just_woke_light = false;
    } else if (pm->state == TOG_PWR_SLEEP1 || pm->state == TOG_PWR_SLEEP2) {
        pm->just_woke_light = true;
        pm->just_woke_deep  = false;
    } else {
        pm->just_woke_light = false;
        pm->just_woke_deep  = false;
    }
    pm->state         = TOG_PWR_RUN;
    pm->run_node      = TOG_RUN_0;
    pm->still_frames  = 0;
    pm->hold_on_cnt   = 0;
    pm->has_sleep_ref = false;
}

static void extract_grid64(
    const int16_t *roi_ptr, int32_t rw, int32_t rh, int32_t stride,
    int16_t dst[64])
{
    for (int32_t iy = 0; iy < 8; ++iy) {
        int32_t y = (rh > 1) ? ((iy * (rh - 1)) / 7) : 0;
        const int16_t *row = roi_ptr + y * stride;
        for (int32_t ix = 0; ix < 8; ++ix) {
            int32_t x = (rw > 1) ? ((ix * (rw - 1)) / 7) : 0;
            dst[iy * 8 + ix] = row[x];
        }
    }
}

void tog_power_capture_sleep_ref(
    TogPowerManager *pm,
    const int16_t *roi_ptr, int32_t rw, int32_t rh, int32_t stride,
    int32_t cur_raw_var_q8)
{
    if (!pm || !roi_ptr || rw <= 0 || rh <= 0 || stride < rw) return;
    extract_grid64(roi_ptr, rw, rh, stride, pm->sleep_ref_raw_sub);
    pm->sleep_ref_var_q8 = (cur_raw_var_q8 > 0) ? cur_raw_var_q8 : 0;
    pm->has_sleep_ref    = true;
}

bool tog_power_check_sleep_wake(
    TogPowerManager *pm,
    const int16_t *roi_ptr, int32_t rw, int32_t rh, int32_t stride,
    int32_t cur_raw_var_q8, int32_t raw_cov00_q8,
    int32_t csbc_bs00_q8, int32_t th_coast_var_q8)
{
    if (!pm || pm->state < TOG_PWR_SLEEP1 || !pm->has_sleep_ref || !roi_ptr || rw <= 0 || rh <= 0 || stride < rw) {
        return false;
    }

    /* (a) 64-pt deterministic raw SAD: fast illumination / dust / texture shift wakeup */
    int16_t cur_sub[64];
    extract_grid64(roi_ptr, rw, rh, stride, cur_sub);
    int64_t sum_abs = 0;
    for (int32_t i = 0; i < 64; ++i) {
        int32_t d = (int32_t)cur_sub[i] - (int32_t)pm->sleep_ref_raw_sub[i];
        sum_abs += (d < 0) ? -d : d;
    }
    int64_t sad_q4 = sum_abs >> 2; /* (sum_abs * 16) / 64 */
    if (sad_q4 >= (int64_t)pm->cfg.sleep_wake_sad_q4) {
        pm->wake_by_sad_cnt++;
        return true;
    }

    /* (b) CSBC-aware 1-point (0,0) decorrelation (avoids glass Sleep-Lock under static FPN) */
    int32_t ref_v      = (pm->sleep_ref_var_q8 > 0) ? pm->sleep_ref_var_q8 : 0;
    int32_t cur_v      = (cur_raw_var_q8 > 0) ? cur_raw_var_q8 : 0;
    int32_t min_var    = (ref_v < cur_v) ? ref_v : cur_v;
    int32_t bs00       = (csbc_bs00_q8 > 0) ? csbc_bs00_q8 : 0;
    int32_t excess_ref = (ref_v > bs00) ? (ref_v - bs00) : 0;
    int32_t decorr_q8  = min_var - raw_cov00_q8;
    int32_t coast_th   = (th_coast_var_q8 > 0) ? th_coast_var_q8 : 16;
    int32_t eight_exc  = excess_ref >> 3;
    int32_t dyn_floor  = (coast_th * 2 > eight_exc) ? (coast_th * 2) : eight_exc;
    int32_t req_decorr = (pm->cfg.sleep_wake_decorr_q8 > dyn_floor) ? pm->cfg.sleep_wake_decorr_q8 : dyn_floor;
    if (min_var > 0 && decorr_q8 > req_decorr) {
        pm->wake_by_decorr_cnt++;
        return true;
    }

    /* (c) New dust particle entering sensor FOV on glass during sleep */
    int32_t cur_excess = cur_v - bs00;
    int32_t dust_jump  = (pm->cfg.sleep_wake_decorr_q8 > (coast_th * 2)) ? pm->cfg.sleep_wake_decorr_q8 : (coast_th * 2);
    if (bs00 > 0 && cur_excess > (excess_ref + dust_jump) && cur_excess > (coast_th * 3)) {
        pm->wake_by_dust_cnt++;
        return true;
    }

    return false;
}

TogPowerState tog_power_step(
    TogPowerManager *pm,
    int32_t raw_dx_q8, int32_t raw_dy_q8,
    int32_t delta_x, int32_t delta_y,
    bool is_lifted)
{
    if (!pm) return TOG_PWR_RUN;
    pm->sampled_frames++;
    pm->just_woke_light = false;
    pm->just_woke_deep  = false;

    if (!pm->cfg.enable) {
        pm->state        = TOG_PWR_RUN;
        pm->run_node     = TOG_RUN_0;
        pm->still_frames = 0;
        pm->hold_on_cnt  = 0;
        return TOG_PWR_RUN;
    }

    int32_t prev_div = (pm->cfg.dynamic_fps_enable && pm->state == TOG_PWR_RUN) ? (1 << (int)pm->run_node) : 1;
    int32_t motion_q8 = i32_abs(raw_dx_q8) + i32_abs(raw_dy_q8);
    int32_t per_frame_motion_q8 = (prev_div > 1) ? (motion_q8 / prev_div) : motion_q8;

    if (pm->cfg.dynamic_fps_enable) {
        if (is_lifted) {
            pm->run_node    = TOG_RUN_0;
            pm->hold_on_cnt = 0;
        } else {
            TogRunNode target_node;
            if (per_frame_motion_q8 >= pm->cfg.run_vel_thd0_q8)      target_node = TOG_RUN_0;
            else if (per_frame_motion_q8 >= pm->cfg.run_vel_thd1_q8) target_node = TOG_RUN_1;
            else if (per_frame_motion_q8 >= pm->cfg.run_vel_thd2_q8) target_node = TOG_RUN_2;
            else                                                     target_node = TOG_RUN_3;

            if (target_node < pm->run_node) {
                /* Immediate upshift for 0-lag cursor response */
                pm->run_node    = target_node;
                pm->hold_on_cnt = 0;
            } else if (target_node > pm->run_node) {
                pm->hold_on_cnt++;
                if (pm->hold_on_cnt >= pm->hold_on_frames) {
                    pm->run_node    = (TogRunNode)((int)pm->run_node + 1);
                    pm->hold_on_cnt = 0;
                }
            } else {
                pm->hold_on_cnt = 0;
            }
        }
    } else {
        pm->run_node    = TOG_RUN_0;
        pm->hold_on_cnt = 0;
    }

    bool is_moving = (!is_lifted) && ((delta_x != 0 || delta_y != 0) || (per_frame_motion_q8 >= pm->cfg.still_vel_thd_q8));

    if (is_moving) {
        if (pm->state == TOG_PWR_SLEEP3) {
            pm->just_woke_deep = true;
            pm->wake_by_motion_cnt++;
        } else if (pm->state == TOG_PWR_SLEEP1 || pm->state == TOG_PWR_SLEEP2) {
            pm->just_woke_light = true;
            pm->wake_by_motion_cnt++;
        }
        pm->state         = TOG_PWR_RUN;
        pm->still_frames  = 0;
        pm->has_sleep_ref = false;
        return TOG_PWR_RUN;
    }

    pm->still_frames++;
    if (pm->still_frames >= pm->sleep3_frames)      pm->state = TOG_PWR_SLEEP3;
    else if (pm->still_frames >= pm->sleep2_frames) pm->state = TOG_PWR_SLEEP2;
    else if (pm->still_frames >= pm->sleep1_frames) pm->state = TOG_PWR_SLEEP1;
    else                                            pm->state = TOG_PWR_RUN;

    return pm->state;
}
