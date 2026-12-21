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

typedef enum {
    TOG_RUN_0 = 0, /* 1x nominal frame rate (div 1) */
    TOG_RUN_1 = 1, /* 1/2 rate (div 2) */
    TOG_RUN_2 = 2, /* 1/4 rate (div 4) */
    TOG_RUN_3 = 3  /* 1/8 rate (div 8) */
} TogRunNode;

typedef struct {
    int32_t enable;                /* 0=always RUN, 1=enable sleep transitions */
    int32_t run_to_sleep1_ms;      /* default 256 ms */
    int32_t sleep1_to_sleep2_ms;   /* default 30000 ms (30 s) */
    int32_t sleep2_to_sleep3_ms;   /* default 120000 ms (120 s) */
    int32_t still_vel_thd_q8;      /* |vx|+|vy| below this counts as still (default 16 = 1/16 px) */
    int32_t deep_sleep_clear_bs;   /* 0=retention B_S (0-latency wake), 1=clear B_S on Sleep3 wake */
    int32_t dynamic_fps_enable;    /* 0=always sample (legacy compat), 1=Run0..3 + HoldOn + Sleep div16..256 */
    int32_t hold_on_ms;            /* anti-downshift hysteresis duration per Run stage (default 40 ms) */
    int32_t run_vel_thd0_q8;       /* >= 256 (1.0 px/f) -> Run0 */
    int32_t run_vel_thd1_q8;       /* >= 64  (0.25 px/f) -> Run1 */
    int32_t run_vel_thd2_q8;       /* >= 16  (1/16 px/f) -> Run2; below -> Run3 */
    int32_t sleep_wake_sad_q4;     /* 64-pt raw SAD wakeup threshold in Q.4 (default 24 = 1.5 LSB) */
    int32_t sleep_wake_decorr_q8;  /* CSBC-excess (0,0) decorrelation wakeup floor in Q.8 (default 64) */
} TogPowerConfig;

typedef struct {
    TogPowerConfig cfg;
    TogPowerState  state;
    TogRunNode     run_node;
    int32_t        frame_rate;
    int64_t        still_frames;
    int64_t        sleep1_frames;
    int64_t        sleep2_frames;
    int64_t        sleep3_frames;
    int64_t        hold_on_frames;
    int64_t        hold_on_cnt;
    uint64_t       poll_tick;
    bool           just_woke_light;
    bool           just_woke_deep;
    bool           has_sleep_ref;
    int32_t        sleep_ref_var_q8;
    int16_t        sleep_ref_raw_sub[64]; /* 128 B deterministic 8x8 raw snapshot on Sleep entry */
    uint32_t       wake_by_sad_cnt;
    uint32_t       wake_by_decorr_cnt;
    uint32_t       wake_by_dust_cnt;
    uint32_t       wake_by_motion_cnt;
    uint32_t       skipped_frames;
    uint32_t       sampled_frames;
} TogPowerManager;

void tog_power_config_defaults(TogPowerConfig *cfg);
void tog_power_init(TogPowerManager *pm, const TogPowerConfig *cfg, int32_t frame_rate);

/*
 * Step power state machine once per sampled frame.
 * Sets pm->just_woke_light / pm->just_woke_deep on wake transition from sleep.
 */
TogPowerState tog_power_step(
    TogPowerManager *pm,
    int32_t raw_dx_q8, int32_t raw_dy_q8,
    int32_t delta_x, int32_t delta_y,
    bool is_lifted);

int32_t tog_power_get_clock_div(const TogPowerManager *pm);
bool tog_power_should_sample(TogPowerManager *pm);
void tog_power_tick_idle(TogPowerManager *pm);
void tog_power_tick_sleep_stay(TogPowerManager *pm);
void tog_power_force_wake(TogPowerManager *pm);
void tog_power_capture_sleep_ref(
    TogPowerManager *pm,
    const int16_t *roi_ptr, int32_t rw, int32_t rh, int32_t stride,
    int32_t cur_raw_var_q8);
bool tog_power_check_sleep_wake(
    TogPowerManager *pm,
    const int16_t *roi_ptr, int32_t rw, int32_t rh, int32_t stride,
    int32_t cur_raw_var_q8, int32_t raw_cov00_q8,
    int32_t csbc_bs00_q8, int32_t th_coast_var_q8);

#ifdef __cplusplus
}
#endif

#endif /* TOG_POWER_H */
