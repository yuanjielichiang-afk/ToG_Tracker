/*
 * ==============================================================================
 * ToG Standalone DLL - Pure C99 Lift-off (3-Tier LoD) & Super-Low Guard
 * ==============================================================================
 * Combines 3 physical cues to detect lift-off robustly on both desk and glass:
 *   1. Super-low luminance cutoff (instant airborne dark sensor guard).
 *   2. Optical near/far illumination zone gradient (|yFar - yNear|).
 *   3. 3-tier Image Quality (LodThdIQ High/Med/Low) + Y contrast hysteresis.
 * Protects online CSBC B_S table from airborne frame pollution.
 */

#ifndef TOG_LIFT_H
#define TOG_LIFT_H

#include <stdint.h>
#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    int32_t lift_mode;            /* 0=super-low only, 1=normal, 2=LoD, 3=LoD enhanced */
    int32_t super_low_enable;     /* 1=enable dark/airborne cutoff */
    int32_t super_low_y_thd0;     /* default 8 */
    int32_t super_low_y_thd1;     /* default 16 */
    int32_t super_low_diff_thd;   /* default 4 */

    /* Optical near/far illumination zones (relative to ROI) */
    int32_t near_x0, near_y0, near_w, near_h;
    int32_t far_x0,  far_y0,  far_w,  far_h;

    /* 3-tier IQ thresholds [0..2]: enter lift (H/M/L); [3..5]: exit lift (H/M/L) */
    int32_t lod_thd_iq[6];
    int32_t lod_thd_y_mean_in;    /* default 70 */
    int32_t lod_thd_y_mean_out;   /* default 75 */
    int32_t lod_diff_max_in;      /* default 20 */
    int32_t lod_diff_max_out;     /* default 25 */
    int32_t lod_diff_zone_in;     /* default 20 */
    int32_t lod_diff_zone_out;    /* default 15 */
    int32_t lock_in_count;        /* default 2 */
    int32_t escape_count;         /* default 2 */
} TogLiftConfig;

typedef struct {
    TogLiftConfig cfg;
    bool          is_lifted;
    int32_t       enter_cnt;
    int32_t       exit_cnt;
    int32_t       y_near_mean8;
    int32_t       y_far_mean8;
    int32_t       last_iq_metric;
} TogLiftDetector;

void tog_lift_config_defaults(TogLiftConfig *cfg);
void tog_lift_init(TogLiftDetector *ld, const TogLiftConfig *cfg);

/*
 * Evaluate lift state for the current ROI frame.
 * iq_metric: normalized image quality score (from previous/current frame squal or raw contrast).
 * Returns true if the mouse is currently lifted / airborne.
 */
bool tog_lift_step(
    TogLiftDetector *ld,
    const int16_t *roi_ptr, int32_t roi_w, int32_t roi_h, int32_t stride,
    int32_t bit_depth, int32_t y_mean8, int32_t y_max8, int32_t iq_metric);

#ifdef __cplusplus
}
#endif

#endif /* TOG_LIFT_H */
