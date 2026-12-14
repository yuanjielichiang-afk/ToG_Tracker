/*
 * ==============================================================================
 * ToG Standalone DLL - Pure C99 Hardware AE/AG Closed-Loop Controller
 * ==============================================================================
 * Clean-room C99 implementation designed to work synergistically with ToG's
 * zero-pixel-gain AE pure scalar (AeScalarMode = raw_sum).
 *   - Exposure-first brighten / gain-first darken policy minimizes sensor noise.
 *   - Hysteresis lock-in/lock-out band prevents shutter oscillation.
 */

#ifndef TOG_AE_H
#define TOG_AE_H

#include <stdint.h>
#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef char (*TogWriteExpoCb)(int);
typedef char (*TogWriteGainCb)(int);
typedef char (*TogReadExpoCb)(int *);
typedef char (*TogReadGainCb)(int *);

typedef struct {
    int32_t enable;         /* 0=off, 1=on */
    int32_t win_x0;         /* AE window relative to ROI */
    int32_t win_y0;
    int32_t win_w;
    int32_t win_h;
    int32_t y_target;       /* 8-bit target luminance (e.g. 90) */
    int32_t y_margin_in;    /* Lock-in half-band (e.g. 15) */
    int32_t y_margin_out;   /* Lock-out half-band (e.g. 20) */
    int32_t ae_stage_init;
    int32_t ae_stage_min;
    int32_t ae_stage_max;
    int32_t ag_stage_init;
    int32_t ag_stage_min;
    int32_t ag_stage_max;
    int32_t check_period;   /* Frame interval while locked */
} TogAeConfig;

typedef struct {
    TogAeConfig    cfg;
    TogWriteExpoCb wr_expo;
    TogWriteGainCb wr_gain;
    TogReadExpoCb  rd_expo;
    TogReadGainCb  rd_gain;

    int32_t        expo_idx;
    int32_t        gain_idx;
    bool           locked;
    bool           sw_sim_enable;
    int32_t        frame_cnt;
    int32_t        last_y_mean8;
    int32_t        last_y_max8;
    int32_t        last_y_min8;
} TogAeController;

void tog_ae_config_defaults(TogAeConfig *cfg);

void tog_ae_init(
    TogAeController *ae, const TogAeConfig *cfg,
    TogWriteExpoCb wr_expo, TogWriteGainCb wr_gain,
    TogReadExpoCb rd_expo, TogReadGainCb rd_gain);

/* Compute 8-bit normalized mean/max/min inside AE window of ROI and step AE/AG FSM. */
void tog_ae_step(
    TogAeController *ae,
    const int16_t *roi_ptr, int32_t roi_w, int32_t roi_h, int32_t stride,
    int32_t bit_depth, int32_t sw_sim_ae_idx);

bool tog_ae_set_sw_sim(
    TogAeController *ae,
    int32_t y_target, int32_t y_mrg_in, int32_t min_idx, int32_t max_idx,
    int32_t x0, int32_t y0, int32_t w, int32_t h);

void tog_ae_disable_sw_sim(TogAeController *ae);

#ifdef __cplusplus
}
#endif

#endif /* TOG_AE_H */
