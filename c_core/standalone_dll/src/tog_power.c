/*
 * ==============================================================================
 * ToG Standalone DLL - Pure C99 Power / Sleep State Machine Implementation
 * ==============================================================================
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
    cfg->deep_sleep_clear_bs = 0;  /* Retention Reg preserves 82B B_S by default */
}

void tog_power_init(TogPowerManager *pm, const TogPowerConfig *cfg, int32_t frame_rate) {
    if (!pm) return;
    memset(pm, 0, sizeof(*pm));
    if (cfg) pm->cfg = *cfg;
    else     tog_power_config_defaults(&pm->cfg);

    pm->frame_rate = (frame_rate > 0) ? frame_rate : 2000;
    pm->state      = TOG_PWR_RUN;

    /* Precompute frame thresholds from ms and frame_rate (minimum 1 frame) */
    int64_t f1 = ((int64_t)pm->cfg.run_to_sleep1_ms * pm->frame_rate + 500) / 1000;
    int64_t f2 = ((int64_t)pm->cfg.sleep1_to_sleep2_ms * pm->frame_rate + 500) / 1000;
    int64_t f3 = ((int64_t)pm->cfg.sleep2_to_sleep3_ms * pm->frame_rate + 500) / 1000;
    pm->sleep1_frames = (f1 > 0) ? f1 : 1;
    pm->sleep2_frames = pm->sleep1_frames + ((f2 > 0) ? f2 : 1);
    pm->sleep3_frames = pm->sleep2_frames + ((f3 > 0) ? f3 : 1);
}

TogPowerState tog_power_step(
    TogPowerManager *pm,
    int32_t raw_dx_q8, int32_t raw_dy_q8,
    int32_t delta_x, int32_t delta_y,
    bool is_lifted)
{
    if (!pm) return TOG_PWR_RUN;
    pm->just_woke_light = false;
    pm->just_woke_deep  = false;

    if (!pm->cfg.enable) {
        pm->state = TOG_PWR_RUN;
        pm->still_frames = 0;
        return TOG_PWR_RUN;
    }

    int32_t motion_q8 = i32_abs(raw_dx_q8) + i32_abs(raw_dy_q8);
    bool is_moving = (!is_lifted) && ((delta_x != 0 || delta_y != 0) || (motion_q8 >= pm->cfg.still_vel_thd_q8));

    if (is_moving) {
        if (pm->state == TOG_PWR_SLEEP3) {
            pm->just_woke_deep = true;
        } else if (pm->state == TOG_PWR_SLEEP1 || pm->state == TOG_PWR_SLEEP2) {
            pm->just_woke_light = true;
        }
        pm->state = TOG_PWR_RUN;
        pm->still_frames = 0;
        return TOG_PWR_RUN;
    }

    pm->still_frames++;
    if (pm->still_frames >= pm->sleep3_frames)      pm->state = TOG_PWR_SLEEP3;
    else if (pm->still_frames >= pm->sleep2_frames) pm->state = TOG_PWR_SLEEP2;
    else if (pm->still_frames >= pm->sleep1_frames) pm->state = TOG_PWR_SLEEP1;
    else                                            pm->state = TOG_PWR_RUN;

    return pm->state;
}
