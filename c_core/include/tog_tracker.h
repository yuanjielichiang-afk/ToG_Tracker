/*
 * ==============================================================================
 * ToG Tracker C99 Core - Bit-True Pure-Integer Tracker Header
 * ==============================================================================
 * Zero-malloc, zero-float, standard C99 bit-exact port of fixed_point_core.py.
 */

#ifndef TOG_TRACKER_H
#define TOG_TRACKER_H

#include <stdint.h>
#include <stdbool.h>
#include "tog_config.h"
#include "tog_landing.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    TOG_CSBC_STATE_OFF         = 0,
    TOG_CSBC_STATE_COLD_WARMUP = 1,
    TOG_CSBC_STATE_ADAPT       = 2,
    TOG_CSBC_STATE_FROZEN      = 3,
    TOG_CSBC_STATE_INIT_CALIB  = 4,
    TOG_CSBC_STATE_TL_ADAPT    = 5
} TogCsbcState;

typedef struct {
    int32_t sup_jtr_mode;
    int32_t sup_jtr_in_thd_q8;
    int32_t sup_jtr_out_thd_q8;
    int32_t sup_jtr_in_cnt;
    int32_t hyster_mode;
    int32_t hyster_step_thd_q8;
    int32_t hyster_diag_min_len_q8;

    int32_t rem_x_q8;
    int32_t rem_y_q8;
    int32_t sup_jtr_in_state; /* 0=OUT, 1=IN */
    int32_t sup_jtr_cnt;
    int32_t prev_sign_x;
    int32_t prev_sign_y;
    int32_t prev_raw_dx_q8;
    int32_t prev_raw_dy_q8;
    int32_t prev_out_dx_q8;
    int32_t prev_out_dy_q8;

    uint32_t jtr_suppressed_frames;
    uint32_t hyster_held_frames;
    uint32_t reversal_glitches_before;
    uint32_t reversal_glitches_after;
} TogPostProc;

typedef struct {
    int8_t dy1;
    int8_t dx1;
    int8_t dy2;
    int8_t dx2;
    uint8_t has_pair; /* 1 = pair (p1, p2), 0 = center (0, 0) */
} TogSymLagPair;

typedef struct {
    int32_t  frame_idx;
    int32_t  out_dx_q8;       /* Per-frame output delta X in Q.8 (1/256 px) */
    int32_t  out_dy_q8;       /* Per-frame output delta Y in Q.8 (1/256 px) */
    int32_t  raw_dx_q8;       /* Pre-postproc delta X in Q.8 */
    int32_t  raw_dy_q8;       /* Pre-postproc delta Y in Q.8 */
    int32_t  out_global_x_q8; /* Cumulative post-processed X in Q.8 */
    int32_t  out_global_y_q8; /* Cumulative post-processed Y in Q.8 */
    int32_t  best_score;      /* Peak Q.8 covariance score */
    int32_t  squal_int;       /* Integer SQUAL quality metric */
    int32_t  ref_idx;         /* Current reference frame index */
    bool     kf_updated;      /* True if keyframe updated or surface switched */
    bool     is_coasting;     /* True if coasting this frame */
    TogSurfaceType active_surface;
    TogCsbcState   csbc_state;
} TogStepResult;

typedef struct {
    /* Active configuration copy */
    TogConfig cfg;

    /* Active runtime filter & subpixel parameters (mutated by Stage D auto surface) */
    TogFilterType   active_filter;
    int32_t         feat_bits;
    int32_t         feat_shift;
    int32_t         subpel_bit;
    int32_t         glass_feat_bits;
    int32_t         glass_feat_shift;
    TogFilterType   glass_filter_type;

    /* Feature map buffers (static, zero malloc) */
    int32_t  feat_w;
    int32_t  feat_h;
    bool     has_ref;
    bool     has_anchor;
    int16_t  ref_feat[TOG_MAX_PIXELS];
    int16_t  cur_feat[TOG_MAX_PIXELS];
    int16_t  anchor_feat[TOG_MAX_PIXELS];
    int16_t  tl_ref_feat[TOG_MAX_PIXELS]; /* Snapshot when KF updates on same frame as TL adapt (or snap0 in pixel_med3) */
    int16_t  px_snap1[TOG_MAX_PIXELS];    /* Startup-only 2nd decorrelated snapshot for pixel_med3 */
    int16_t  px_clean_raw[TOG_MAX_PIXELS];/* Streaming FPN-subtracted raw buffer (0 B combinational in RTL) */
    int32_t  scratch_i32[TOG_MAX_PIXELS]; /* Intermediate buffer for box2/saddle3 */
    bool     px_fpn_init;
    int32_t  px_fpn_stage;                /* 0=snap0, 1=avg2, 2=med3 ghost-free */
    int32_t  px_fpn_bg;
    int32_t  px_travel_q8;
    int32_t  px_snap_dx_q8;
    int32_t  px_snap_dy_q8;
    int32_t  px_snap_frame;

    /* Reference & anchor frame metadata */
    int32_t  ref_idx;
    int32_t  ref_bg_level;
    int32_t  cur_bg_level;
    int32_t  bg_cal_level;
    int32_t  frame_ae_scale_q8;
    int32_t  ae_scale_min_q8;
    int32_t  ae_scale_max_q8;
    bool     ae_scale_initialized;

    /* CSBC table & thresholds */
    bool         has_bs_table;       /* Active table pointer non-null */
    bool         has_glass_bs_table; /* Glass profile backup */
    int32_t      csbc_max_lag;
    int32_t      bs_table_q8[TOG_MAX_CSBC_GRID];       /* (2L+1)x(2L+1) row-major */
    int32_t      glass_bs_table_q8[TOG_MAX_CSBC_GRID]; /* Preserved across glass<->desk switches */
    int32_t      base_bs00_q8;
    int32_t      csbc_bs00_q8;
    int32_t      th_coast_sc_q8;
    int32_t      th_coast_var_q8;
    int32_t      th_kf_var_q8;
    bool         bs_valid;
    TogCsbcState csbc_state;

    /* Stage C online CSBC FSM & 41-entry center-symmetric time-sliced scan state */
    int32_t       anchor_bg;
    int32_t       anchor_frame;
    int32_t       anchor_var_q8;
    int32_t       anchor_dx_q8;
    int32_t       anchor_dy_q8;
    int64_t       csbc_decorr_d2_q16;
    int32_t       init_calib_ref_var_q8;
    uint32_t      cold_blind_frames;
    int32_t       csbc_updates;
    int32_t       csbc_rejected;
    int32_t       tl_csbc_updates;
    int32_t       tl_csbc_rejected;
    int32_t       csbc_warmup_done_frame;
    int32_t       anchor_mini_w;
    int32_t       anchor_mini_h;
    int32_t       anchor_mini_x0;
    int32_t       anchor_mini_y0;
    int32_t       bs_fast_adapt_rem;
    int32_t       bs_overest_cnt;

    bool          csbc_scan_active;
    int32_t       csbc_scan_idx;
    int32_t       csbc_scan_sub_idx;
    int32_t       csbc_scan_max_raw;
    int32_t       csbc_scan_max_asym;
    int32_t       csbc_scan_pair_tmp;
    int32_t       num_sym_pairs;
    TogSymLagPair sym_pairs[TOG_MAX_CSBC_PAIRS];
    int32_t       csbc_obs_buf[TOG_MAX_CSBC_PAIRS];

    /* Tracking displacement, velocity & keyframe thresholds (Q.8 / Q.16) */
    int64_t  kf_d2_q16;
    int64_t  max_d2_q16;
    int32_t  last_dx_q8;
    int32_t  last_dy_q8;
    int32_t  global_x_q8;
    int32_t  global_y_q8;
    int32_t  out_global_x_q8;
    int32_t  out_global_y_q8;
    int32_t  vx_q8;
    int32_t  vy_q8;
    int32_t  consec_coast;
    bool     in_coasting;
    int32_t  coast_recover_cnt;

    /* Stage D auto surface classifier state */
    TogSurfaceType active_surface;
    int32_t        surface_debounce_cnt;
    uint32_t       surface_switches;
    uint32_t       glass_frames;
    uint32_t       desk_frames;

    /* Stage 6 output post-processor */
    TogPostProc post_proc;

    /* High-speed landing velocity acquisition (Skating guard, switchable Plan 1/2/3) */
    TogLandingAcq landing;
    int32_t       consec_loss_cnt;
    uint32_t      loss_reacq_count;

    /* Diagnostics & overflow counters */
    uint32_t frames;
    uint32_t coast_frames;
    uint32_t coast_sharp_rejects;
    uint32_t coast_exit_holds;
    uint32_t center_hit_frames;
    uint32_t border_hit_frames;
    uint32_t recenter_frames;
    uint32_t keyframe_updates;
    uint32_t spike_clamped_frames;
    uint32_t overflow_count;
    uint64_t sat_pixels;
    uint64_t total_feature_pixels;
    int32_t  max_filter_acc;
    int32_t  max_corr_acc;
    int64_t  max_mul_acc;
    int64_t  max_subpel_det;
    uint32_t subpel_fallback_1d_count;
    int32_t  frame_csbc_scan_evals;
    int32_t  frame_recenter_evals;
    int32_t  max_corr_evals_per_frame;
} TogTracker;

/* Shared bit-true integer math primitives */
int64_t tog_sym_round_rshift(int64_t val, int sh);
int32_t tog_frac_div_sat1_round(int64_t numer, int64_t denom, int frac_bits);
int32_t tog_ratio_q8_clamp_2x(int32_t num, int32_t den);
int32_t tog_inv_q16(int32_t n);

/* Filter primitives (exported for unit tests / modularity) */
typedef struct {
    int32_t feat_w;
    int32_t feat_h;
    int32_t sat_cnt;
    int32_t total_pix;
    int32_t max_acc;
    int32_t ovf_cnt;
} TogFilterMeta;

TogFilterMeta tog_filter_bandpass3x7(
    const int16_t *raw, int w, int h, int stride,
    int shift_bits, int feat_bits, int16_t *out_feat);

TogFilterMeta tog_filter_corner3x3(
    const int16_t *raw, int w, int h, int stride,
    int shift_bits, int feat_bits, int flat_bias, int acc_bits, int16_t *out_feat);

TogFilterMeta tog_filter_box2_saddle3(
    const int16_t *raw, int w, int h, int stride,
    int shift_bits, int feat_bits, int32_t *scratch_i32, int16_t *out_feat);

TogFilterMeta tog_filter_optnavi_ctrl(
    const int16_t *raw, int w, int h, int stride,
    int shift_bits, int feat_bits, int flat_bias, int32_t *scratch_i32, int16_t *out_feat);

TogFilterMeta tog_filter_bandpass3x7_r0(
    const int16_t *raw, int w, int h, int stride,
    int shift_bits, int feat_bits, int16_t *out_feat);

TogFilterMeta tog_filter_box2_lap4(
    const int16_t *raw, int w, int h, int stride,
    int shift_bits, int feat_bits, int32_t *scratch_i32, int16_t *out_feat);

TogFilterMeta tog_filter_box2_lap8(
    const int16_t *raw, int w, int h, int stride,
    int shift_bits, int feat_bits, int32_t *scratch_i32, int16_t *out_feat);

TogFilterMeta tog_filter_dog5x5_zn(
    const int16_t *raw, int w, int h, int stride,
    int shift_bits, int feat_bits, int16_t *out_feat);

TogFilterMeta tog_filter_wide_dog5x5(
    const int16_t *raw, int w, int h, int stride,
    int shift_bits, int feat_bits, int16_t *out_feat);

/* Subpixel primitives */
typedef struct {
    int32_t dx_q;
    int32_t dy_q;
    bool    used_fallback_1d;
    int64_t abs_det_or_den;
    int32_t ovf_cnt;
} TogSubpelOut;

TogSubpelOut tog_subpel_eval_ex(
    const int64_t z[9], TogSubpixelMode mode, int subpel_bit,
    bool clamp_q6_63, int32_t den_damp_q12);
TogSubpelOut tog_subpel_eval(const int64_t z[9], TogSubpixelMode mode, int subpel_bit);

/* Post-processor API */
void tog_postproc_init(TogPostProc *pp, const TogConfig *cfg);
void tog_postproc_reset(TogPostProc *pp);
void tog_postproc_process(
    TogPostProc *pp, int32_t fdx_q8, int32_t fdy_q8,
    int32_t vx_q8, int32_t vy_q8, int32_t *out_dx_q8, int32_t *out_dy_q8);

/* Tracker lifecycle API */
void tog_tracker_init(
    TogTracker *t, const TogConfig *cfg,
    const int32_t *opt_bs_table_q8, int32_t opt_bg_cal_level);

void tog_tracker_on_lift_land(TogTracker *t);
void tog_tracker_on_sleep_wake(TogTracker *t, bool deep_sleep);

/*
 * Lightweight 1-point (0,0) sleep-poll evaluation: runs feature filter and evaluates
 * (0,0) raw auto-variance and ref<->cur covariance without advancing tracking/CSBC FSM.
 * When sync_ref is true (on sleep entry), locks ref_feat to current frame for 1-pt wake reference.
 */
bool tog_tracker_eval_sleep_1pt(
    TogTracker *t, const int16_t *raw_ptr, int roi_w, int roi_h, int raw_stride,
    bool sync_ref,
    int32_t *out_raw_var_q8, int32_t *out_cov00_q8,
    int32_t *out_bs00_q8, int32_t *out_th_coast_var_q8);

/*
 * Process one cropped ROI frame (raw_ptr with row stride in int16 samples).
 * Returns true on success.
 */
bool tog_tracker_step(
    TogTracker *t, const int16_t *raw_ptr, int roi_w, int roi_h, int raw_stride,
    int32_t frame_idx, TogStepResult *out_res);

/* Load offline static_bias_table.csv (or flat 81-int table) for bit-true parity tests. */
bool tog_load_bs_csv(const char *csv_path, int32_t *out_bs_q8, int32_t *out_max_lag);

#ifdef __cplusplus
}
#endif

#endif /* TOG_TRACKER_H */
