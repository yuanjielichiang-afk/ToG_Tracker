/*
 * ==============================================================================
 * ToG Tracker C99 Core - Unified DLL Bridge Interface
 * ==============================================================================
 * Shared contract used by BOTH:
 *   - Plan A (Thin <60-line Hook inside legacy C:\git libnavi.dll)
 *   - Plan B (Future 100% standalone zero-OpenCV libnavi.dll inside ToG_Tracker)
 */

#ifndef TOG_BRIDGE_H
#define TOG_BRIDGE_H

#include <stdint.h>
#include <stdbool.h>
#include "tog_config.h"
#include "tog_tracker.h"
#include "tog_cpi.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    int32_t        delta_x;        /* Final integer CPI counts for mouse cursor */
    int32_t        delta_y;
    int32_t        raw_dx_q8;      /* Internal Q.8 pixel velocity */
    int32_t        raw_dy_q8;
    int32_t        best_score;
    int32_t        squal_int;
    bool           kf_updated;
    bool           is_coasting;
    TogSurfaceType active_surface;
    TogCsbcState   csbc_state;
    int32_t        csbc_updates;
    int32_t        ae_scale_q8;
    uint32_t       overflow_count;
} TogBridgeOutput;

typedef struct {
    TogConfig    cfg;
    TogTracker   tracker;
    TogCpiScaler cpi;
    int32_t      frame_idx;
    int32_t      valid_x0;
    int32_t      valid_y0;
    int32_t      valid_w;
    int32_t      valid_h;
    int32_t      raw_shrink_bit;
    int16_t      roi_buf[TOG_MAX_PIXELS]; /* Shrink / contiguous staging buffer */
    bool         initialized;
} TogBridge;

/*
 * Initialize TogBridge.
 * - tog_cfg_path: optional path to tog_tracker.cfg (NULL or missing => defaults).
 * - valid_*: ROI from host optmouse.cfg (if all 0 and full frame is 64x64,
 *            automatically applies Leo 40x40 ROI (12, 12, 40, 40) per workspace spec).
 * - cpi_x / cpi_y: initial CPI (0 => native subpixel mode).
 * - raw_subpel_bit: fraction bits when cpi == 0 (e.g. 4 for 1/16 px).
 */
bool tog_bridge_init(
    TogBridge *b,
    const char *tog_cfg_path,
    int32_t valid_x0, int32_t valid_y0, int32_t valid_w, int32_t valid_h,
    int32_t raw_shrink_bit,
    int32_t cpi_x, int32_t cpi_y,
    int32_t raw_subpel_bit);

void tog_bridge_set_cpi(TogBridge *b, int32_t cpi_x, int32_t cpi_y);
void tog_bridge_set_filter(TogBridge *b, TogFilterType flt);
void tog_bridge_set_subpixel(TogBridge *b, TogSubpixelMode mode);
void tog_bridge_on_lift(TogBridge *b);
void tog_bridge_on_sleep_wake(TogBridge *b, bool deep_sleep);

/* Lightweight 1-point (0,0) sleep wakeup probe sharing exact ROI & raw_shrink_bit handling */
bool tog_bridge_eval_sleep_1pt(
    TogBridge *b,
    const int16_t *frame_ptr, int32_t full_w, int32_t full_h, int32_t stride,
    bool sync_ref,
    const int16_t **out_roi_ptr, int32_t *out_rw, int32_t *out_rh, int32_t *out_roi_stride,
    int32_t *out_raw_var_q8, int32_t *out_cov00_q8,
    int32_t *out_bs00_q8, int32_t *out_th_coast_var_q8);

/*
 * Process one full sensor frame (supports stride != width).
 * If is_lifted == true, outputs (0, 0) and protects CSBC B_S table from air pollution.
 */
bool tog_bridge_step(
    TogBridge *b,
    const int16_t *frame_ptr, int32_t full_w, int32_t full_h, int32_t stride,
    bool is_lifted,
    TogBridgeOutput *out);

#ifdef __cplusplus
}
#endif

#endif /* TOG_BRIDGE_H */
