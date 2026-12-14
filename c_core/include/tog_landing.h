/*
 * ==============================================================================
 * ToG Tracker C99 Core - High-Speed Landing Velocity Acquisition (Skating Guard)
 * ==============================================================================
 * Clean-room, patent-avoiding (design-around) landing velocity acquisition
 * triggered on Lift -> Land transitions so high-speed gaming "skating" drops
 * (30-75 ips, 6-16 px/frame) lock back inside the standard 3x3 search window
 * without spurious cursor jumps.
 *
 * Supports 3 switchable modes via cfg (LandingPredMode):
 *   0 = off          : Disabled (default, 100% bit-exact with offline Python)
 *   1 = proj1d       : Plan 1 - Dual-axis 1D projection coarse estimate + 2D verify
 *   2 = pyramid      : Plan 2 - 2x2 raw downsampled pyramid coarse search + 3x3 refine
 *   3 = sparse_probe : Plan 3 - Cross-frame history + sparse spiral probe (<=9 evals/frame)
 */

#ifndef TOG_LANDING_H
#define TOG_LANDING_H

#include <stdint.h>
#include <stdbool.h>
#include "tog_config.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    TOG_LAND_IDLE      = 0, /* Normal 3x3 tracking */
    TOG_LAND_ARMED     = 1, /* Currently lifted; waiting for first landing frame */
    TOG_LAND_ACQUIRING = 2  /* Just landed; acquiring true high-speed velocity */
} TogLandingState;

typedef struct {
    int8_t dx;
    int8_t dy;
} TogProbePt;

#define TOG_MAX_PROBES 64

typedef struct {
    TogLandingMode  mode;
    TogLandingState state;
    int32_t         max_range;      /* Max search radius in px (default 12..16) */
    int32_t         confirm_frames; /* Consecutive consistent frames required (default 2) */
    int32_t         sim_thd_q6;     /* Similarity threshold in Q.6 (default 20 => ~0.31) */
    int32_t         max_acq_frames; /* Timeout frames before fallback to normal 3x3 */

    /* Pre-lift remembered integer velocity (for Plan 3 fast re-lock) */
    int32_t         pre_lift_vx;
    int32_t         pre_lift_vy;

    /* Acquisition working state */
    int32_t         acq_frames;
    int32_t         confirm_cnt;
    int32_t         cand_vx;
    int32_t         cand_vy;

    /* Previous raw ROI snapshot (needed by Plan 2 raw 2x2 pyramid) */
    bool            has_prev_raw;
    int32_t         prev_roi_w;
    int32_t         prev_roi_h;
    int16_t         prev_raw[TOG_MAX_PIXELS];

    /* Plan 3 deterministic probe schedule */
    int32_t         num_probes;
    int32_t         probe_idx;
    TogProbePt      probes[TOG_MAX_PROBES];

    /* Diagnostics */
    uint32_t        total_triggers;
    uint32_t        total_locks;
    uint32_t        total_timeouts;
    int32_t         last_lock_frames;
    int32_t         last_lock_vx;
    int32_t         last_lock_vy;
} TogLandingAcq;

/* Forward declaration of TogTracker to avoid circular include */
struct TogTracker_s;

void tog_landing_init(TogLandingAcq *la, const TogConfig *cfg);

/* Record pre-lift velocity and arm landing acquisition on lift-off */
void tog_landing_on_lift(TogLandingAcq *la, int32_t cur_vx_q8, int32_t cur_vy_q8);

/* Save raw ROI copy (used by Plan 2 pyramid) */
void tog_landing_save_raw(TogLandingAcq *la, const int16_t *raw_ptr, int roi_w, int roi_h, int stride);

/*
 * Callback signature for evaluating integer Q.8 covariance between ref_feat and cur_feat
 * at integer shift (ux, uy).
 */
typedef int64_t (*TogEvalCovFn)(
    void *ctx, const int16_t *ref_f, const int16_t *cur_f,
    int32_t ux, int32_t uy, bool apply_csbc);

/*
 * Run one frame of landing velocity acquisition (called only when state == TOG_LAND_ACQUIRING).
 * Returns:
 *   true  -> velocity locked! (*out_vx_q8, *out_vy_q8) ready to seed normal 3x3 tracker.
 *   false -> still acquiring (output should remain 0,0 while ref updates).
 * Sets *out_timed_out = true if acquisition gave up and should fall back to normal 3x3.
 */
bool tog_landing_step(
    TogLandingAcq *la,
    const int16_t *raw_ptr, int roi_w, int roi_h, int raw_stride,
    const int16_t *ref_feat, const int16_t *cur_feat, int feat_w, int feat_h,
    bool has_csbc, int32_t csbc_max_lag,
    TogEvalCovFn eval_cov_fn, void *eval_ctx,
    int32_t *out_vx_q8, int32_t *out_vy_q8, bool *out_timed_out);

#ifdef __cplusplus
}
#endif

#endif /* TOG_LANDING_H */
