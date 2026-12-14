/*
 * ==============================================================================
 * ToG Standalone DLL - Pure C99 Power / Sleep State Machine (Run / Sleep1~3)
 * ==============================================================================
 * Tracks inactivity duration in frames and transitions:
 *   OP_RUN (0) -> OP_SLEEP1 (1) -> OP_SLEEP2 (2) -> OP_SLEEP3 (3)
 * Instant wake-up to OP_RUN on motion or significant frame difference:
 *   - Light Sleep (Sleep1/2) wake -> preserves 82B CSBC B_S table (0-latency).
 *   - Deep Sleep  (Sleep3)   wake -> optionally clears B_S (configurable).
 */

#ifndef TOG_POWER_H
#define TOG_POWER_H

#include <stdint.h>
#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    TOG_PWR_RUN    = 0,
    TOG_PWR_SLEEP1 = 1,
    TOG_PWR_SLEEP2 = 2,
    TOG_PWR_SLEEP3 = 3
} TogPowerState;

typedef struct {
    int32_t enable;                /* 0=always RUN, 1=enable sleep transitions */
    int32_t run_to_sleep1_ms;      /* default 256 ms */
    int32_t sleep1_to_sleep2_ms;   /* default 30000 ms (30 s) */
    int32_t sleep2_to_sleep3_ms;   /* default 120000 ms (120 s) */
    int32_t still_vel_thd_q8;      /* |vx|+|vy| below this counts as still (default 16 = 1/16 px) */
    int32_t deep_sleep_clear_bs;   /* 0=retention B_S (0-latency wake), 1=clear B_S on Sleep3 wake */
} TogPowerConfig;

typedef struct {
    TogPowerConfig cfg;
    TogPowerState  state;
    int32_t        frame_rate;
    int64_t        still_frames;
    int64_t        sleep1_frames;
    int64_t        sleep2_frames;
    int64_t        sleep3_frames;
    bool           just_woke_light;
    bool           just_woke_deep;
} TogPowerManager;

void tog_power_config_defaults(TogPowerConfig *cfg);
void tog_power_init(TogPowerManager *pm, const TogPowerConfig *cfg, int32_t frame_rate);

/*
 * Step power state machine once per frame.
 * Sets pm->just_woke_light / pm->just_woke_deep on wake transition from sleep.
 */
TogPowerState tog_power_step(
    TogPowerManager *pm,
    int32_t raw_dx_q8, int32_t raw_dy_q8,
    int32_t delta_x, int32_t delta_y,
    bool is_lifted);

#ifdef __cplusplus
}
#endif

#endif /* TOG_POWER_H */
