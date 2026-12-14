/*
 * ==============================================================================
 * ToG Tracker C99 Core - High-Speed Landing Velocity Acquisition Implementation
 * ==============================================================================
 * Pure integer C99, zero float, zero dynamic allocation.
 * Implements 3 patent-avoiding schemes selectable via LandingPredMode:
 *   - Plan 1 (TOG_LANDING_PROJ1D)      : Dual-axis 1D projection + Top-2x2 2D verify
 *   - Plan 2 (TOG_LANDING_PYRAMID)     : Raw 2x2 downsampled pyramid + 3x3 refine
 *   - Plan 3 (TOG_LANDING_SPARSE_PROBE): Cross-frame history + spiral probe (<=9 evals/f)
 */

#include "tog_landing.h"
#include "tog_tracker.h"
#include <string.h>

static inline int32_t i32_abs(int32_t v) { return (v < 0) ? -v : v; }
static inline int32_t i32_min(int32_t a, int32_t b) { return (a < b) ? a : b; }
static inline int32_t i32_max(int32_t a, int32_t b) { return (a > b) ? a : b; }
static inline int32_t i32_clamp(int32_t v, int32_t lo, int32_t hi) {
    return (v < lo) ? lo : ((v > hi) ? hi : v);
}

static bool probe_exists(const TogLandingAcq *la, int32_t dx, int32_t dy) {
    for (int32_t i = 0; i < la->num_probes; ++i) {
        if (la->probes[i].dx == dx && la->probes[i].dy == dy) return true;
    }
    return false;
}

static void add_probe(TogLandingAcq *la, int32_t dx, int32_t dy, int32_t max_r) {
    if (la->num_probes >= TOG_MAX_PROBES) return;
    if (i32_abs(dx) > max_r || i32_abs(dy) > max_r) return;
    if (probe_exists(la, dx, dy)) return;
    la->probes[la->num_probes].dx = (int8_t)dx;
    la->probes[la->num_probes].dy = (int8_t)dy;
    la->num_probes++;
}

static void build_sparse_probe_schedule(TogLandingAcq *la, int32_t max_r) {
    la->num_probes = 0;
    la->probe_idx  = 0;

    /* 1. Origin (0,0) first so stationary landing finishes immediately */
    add_probe(la, 0, 0, max_r);

    /* 2. Pre-lift velocity & opposite sweep (classic back-and-forth skating) */
    if (la->pre_lift_vx != 0 || la->pre_lift_vy != 0) {
        add_probe(la,  la->pre_lift_vx,  la->pre_lift_vy, max_r);
        add_probe(la, -la->pre_lift_vx, -la->pre_lift_vy, max_r);
    }

    /* 3. Interleave horizontal & vertical sweeps (+/-3,6,9,12,15) so both X and Y skating lock quickly */
    const int32_t step = 3;
    for (int32_t d = step; d <= max_r; d += step) {
        add_probe(la,  d,  0, max_r);
        add_probe(la, -d,  0, max_r);
        add_probe(la,  0,  d, max_r);
        add_probe(la,  0, -d, max_r);
    }
    /* 4. Diagonal quadrants sorted by ring distance */
    for (int32_t ring = step; ring <= max_r; ring += step) {
        for (int32_t o = step; o <= ring; o += step) {
            add_probe(la,  ring,  o, max_r);
            add_probe(la,  ring, -o, max_r);
            add_probe(la, -ring,  o, max_r);
            add_probe(la, -ring, -o, max_r);
            if (o < ring) {
                add_probe(la,  o,  ring, max_r);
                add_probe(la, -o,  ring, max_r);
                add_probe(la,  o, -ring, max_r);
                add_probe(la, -o, -ring, max_r);
            }
        }
    }
}

void tog_landing_init(TogLandingAcq *la, const TogConfig *cfg) {
    if (!la) return;
    memset(la, 0, sizeof(*la));
    la->mode           = cfg ? cfg->landing_pred_mode : TOG_LANDING_OFF;
    la->max_range      = (cfg && cfg->landing_max_range > 0) ? i32_clamp(cfg->landing_max_range, 2, 20) : 14;
    la->confirm_frames = (cfg && cfg->landing_confirm_frames > 0) ? cfg->landing_confirm_frames : 2;
    la->sim_thd_q6     = (cfg && cfg->landing_sim_thd_q6 > 0) ? cfg->landing_sim_thd_q6 : 20;
    la->max_acq_frames = (cfg && cfg->landing_max_frames > 0) ? cfg->landing_max_frames : 24;
    la->state          = TOG_LAND_IDLE;
}

void tog_landing_on_lift(TogLandingAcq *la, int32_t cur_vx_q8, int32_t cur_vy_q8) {
    if (!la || la->mode == TOG_LANDING_OFF) return;
    /* Remember pre-lift velocity only if not already lifted (preserve last real motion) */
    if (la->state == TOG_LAND_IDLE) {
        la->pre_lift_vx = (int32_t)tog_sym_round_rshift(cur_vx_q8, 8);
        la->pre_lift_vy = (int32_t)tog_sym_round_rshift(cur_vy_q8, 8);
    }
    la->state        = TOG_LAND_ARMED;
    la->acq_frames   = 0;
    la->confirm_cnt  = 0;
    la->cand_vx      = 0;
    la->cand_vy      = 0;
    la->has_prev_raw = false;
}

void tog_landing_save_raw(TogLandingAcq *la, const int16_t *raw_ptr, int roi_w, int roi_h, int stride) {
    if (!la || !raw_ptr || roi_w <= 0 || roi_h <= 0 || roi_w > TOG_MAX_ROI_W || roi_h > TOG_MAX_ROI_H) return;
    for (int y = 0; y < roi_h; ++y) {
        memcpy(la->prev_raw + y * roi_w, raw_ptr + y * stride, (size_t)roi_w * sizeof(int16_t));
    }
    la->prev_roi_w   = roi_w;
    la->prev_roi_h   = roi_h;
    la->has_prev_raw = true;
}

static bool check_similarity(int64_t score, int64_t auto_ref, int64_t auto_cur, int32_t sim_thd_q6) {
    if (score <= 0) return false;
    int64_t min_auto = (auto_ref < auto_cur) ? auto_ref : auto_cur;
    if (min_auto <= 0) return false;
    return (score * 64) >= (min_auto * sim_thd_q6);
}

/* ============================================================================
 * Plan 1: Dual-Axis 1D Projection Coarse Estimate (Zero 2D Large Matrix)
 * ============================================================================
 * Projects RAW ROI (prev_raw vs cur_raw) along X and Y (pure additions) and
 * applies a 5-tap zero-DC, zero-linear-ramp 1D high-pass filter (2*p[i]-p[i-2]-p[i+2])
 * so saddle-type 2D filters (box2_saddle3 = d2/dxdy) do NOT telescope to zero!
 */
static void find_top2_1d_lags(
    const int32_t *a, const int32_t *b, int len, int max_r,
    int32_t out_lags[2])
{
    int64_t scores[TOG_MAX_ROI_W * 2 + 1];
    int32_t lags[TOG_MAX_ROI_W * 2 + 1];
    int32_t cnt = 0;

    int32_t min_ovl = (len + 1) / 2;
    if (min_ovl < 8) min_ovl = 8;

    for (int32_t d = -max_r; d <= max_r; ++d) {
        int32_t i1 = i32_max(0, -d);
        int32_t i2 = i32_min(len, len - d);
        int32_t n = i2 - i1;
        if (n < min_ovl) continue;

        int64_t sum_ab = 0, sum_a = 0, sum_b = 0;
        for (int32_t i = i1; i < i2; ++i) {
            int64_t va = a[i];
            int64_t vb = b[i + d];
            sum_ab += va * vb;
            sum_a  += va;
            sum_b  += vb;
        }
        /* Zero-mean area-normalized 1D covariance (pure integer) */
        int64_t inv = tog_inv_q16(n);
        int64_t avg_ab = tog_sym_round_rshift(sum_ab * inv, 12);
        int64_t avg_a  = tog_sym_round_rshift(sum_a * inv, 16);
        int64_t avg_b  = tog_sym_round_rshift(sum_b * inv, 16);
        int64_t sc = avg_ab - (avg_a * avg_b) * 16;

        lags[cnt]   = d;
        scores[cnt] = sc;
        cnt++;
    }

    int32_t best1_idx = -1;
    int64_t best1 = -(((int64_t)1) << 60);
    for (int32_t k = 0; k < cnt; ++k) {
        if (scores[k] > best1) {
            best1 = scores[k];
            best1_idx = k;
        }
    }
    int32_t lag1 = (best1_idx >= 0) ? lags[best1_idx] : 0;

    /* Pick a genuinely distinct 2nd peak with NMS (|lag2 - lag1| >= 2) */
    int32_t lag2 = 0;
    int64_t best2 = -(((int64_t)1) << 60);
    for (int32_t k = 0; k < cnt; ++k) {
        if (i32_abs(lags[k] - lag1) < 2) continue;
        if (scores[k] > best2) {
            best2 = scores[k];
            lag2  = lags[k];
        }
    }

    out_lags[0] = lag1;
    out_lags[1] = lag2;
}

static void estimate_plan1_proj1d(
    const TogLandingAcq *la,
    const int16_t *raw_ptr, int roi_w, int roi_h, int raw_stride,
    const int16_t *ref_feat, const int16_t *cur_feat, int fw, int fh,
    int32_t eff_r, bool has_csbc,
    TogEvalCovFn eval_cov, void *ctx,
    int32_t *out_vx, int32_t *out_vy, int64_t *out_best_sc,
    int64_t *out_score00, bool *out_sharp_ok)
{
    int32_t hp_xr[TOG_MAX_ROI_W] = {0}, hp_xc[TOG_MAX_ROI_W] = {0};
    int32_t hp_yr[TOG_MAX_ROI_H] = {0}, hp_yc[TOG_MAX_ROI_H] = {0};
    int len_x = 0, len_y = 0;

    if (la && la->has_prev_raw && la->prev_roi_w == roi_w && la->prev_roi_h == roi_h &&
        roi_w >= 12 && roi_h >= 12) {
        /* Raw ROI projection (0 multipliers) -> 5-tap zero-DC/zero-ramp 1D bandpass */
        int32_t px_r[TOG_MAX_ROI_W] = {0}, px_c[TOG_MAX_ROI_W] = {0};
        int32_t py_r[TOG_MAX_ROI_H] = {0}, py_c[TOG_MAX_ROI_H] = {0};
        for (int y = 0; y < roi_h; ++y) {
            const int16_t *rr = la->prev_raw + y * roi_w;
            const int16_t *rc = raw_ptr + y * raw_stride;
            int32_t sy_r = 0, sy_c = 0;
            for (int x = 0; x < roi_w; ++x) {
                int32_t vr = rr[x];
                int32_t vc = rc[x];
                px_r[x] += vr;
                px_c[x] += vc;
                sy_r    += vr;
                sy_c    += vc;
            }
            py_r[y] = sy_r;
            py_c[y] = sy_c;
        }
        len_x = roi_w - 4;
        for (int i = 0; i < len_x; ++i) {
            hp_xr[i] = (int32_t)tog_sym_round_rshift((int64_t)(2 * px_r[i + 2] - px_r[i] - px_r[i + 4]), 4);
            hp_xc[i] = (int32_t)tog_sym_round_rshift((int64_t)(2 * px_c[i + 2] - px_c[i] - px_c[i + 4]), 4);
        }
        len_y = roi_h - 4;
        for (int i = 0; i < len_y; ++i) {
            hp_yr[i] = (int32_t)tog_sym_round_rshift((int64_t)(2 * py_r[i + 2] - py_r[i] - py_r[i + 4]), 4);
            hp_yc[i] = (int32_t)tog_sym_round_rshift((int64_t)(2 * py_c[i + 2] - py_c[i] - py_c[i + 4]), 4);
        }
    } else {
        /* Fallback when prev_raw unavailable: project absolute feature energy |feat| */
        len_x = fw;
        len_y = fh;
        for (int y = 0; y < fh; ++y) {
            const int16_t *rr = ref_feat + y * fw;
            const int16_t *rc = cur_feat + y * fw;
            int32_t sy_r = 0, sy_c = 0;
            for (int x = 0; x < fw; ++x) {
                int32_t vr = i32_abs(rr[x]);
                int32_t vc = i32_abs(rc[x]);
                hp_xr[x] += vr;
                hp_xc[x] += vc;
                sy_r     += vr;
                sy_c     += vc;
            }
            hp_yr[y] = sy_r;
            hp_yc[y] = sy_c;
        }
    }

    int32_t rx = i32_min(eff_r, len_x / 2);
    int32_t ry = i32_min(eff_r, len_y / 2);
    if (rx < 1) rx = 1;
    if (ry < 1) ry = 1;

    int32_t top_x[2], top_y[2];
    find_top2_1d_lags(hp_xr, hp_xc, len_x, rx, top_x);
    find_top2_1d_lags(hp_yr, hp_yc, len_y, ry, top_y);

    /* Verify (0,0), axis-aligned (top_x[0],0), (0,top_y[0]), and Top-2xTop-2 in 2D */
    int64_t score_00 = eval_cov(ctx, ref_feat, cur_feat, 0, 0, has_csbc);
    int64_t best_sc = score_00;
    int32_t best_x = 0, best_y = 0;

    int32_t cand_x[8], cand_y[8];
    int32_t n_cand = 0;
    cand_x[n_cand] = top_x[0]; cand_y[n_cand] = 0;        n_cand++;
    cand_x[n_cand] = 0;        cand_y[n_cand] = top_y[0]; n_cand++;
    for (int iy = 0; iy < 2; ++iy) {
        for (int ix = 0; ix < 2; ++ix) {
            cand_x[n_cand] = top_x[ix];
            cand_y[n_cand] = top_y[iy];
            n_cand++;
        }
    }

    for (int i = 0; i < n_cand; ++i) {
        int32_t cx = cand_x[i];
        int32_t cy = cand_y[i];
        if (cx == 0 && cy == 0) continue;
        bool dup = false;
        for (int j = 0; j < i; ++j) {
            if (cand_x[j] == cx && cand_y[j] == cy) { dup = true; break; }
        }
        if (dup) continue;
        int64_t sc = eval_cov(ctx, ref_feat, cur_feat, cx, cy, has_csbc);
        if (sc > best_sc) {
            best_sc = sc;
            best_x  = cx;
            best_y  = cy;
        }
    }

    /* Local 3x3 polish around best candidate & sharpness check */
    int32_t px = best_x, py = best_y;
    int64_t sum9 = best_sc;
    int32_t cnt9 = 1;
    for (int32_t dy = -1; dy <= 1; ++dy) {
        for (int32_t dx = -1; dx <= 1; ++dx) {
            if (dx == 0 && dy == 0) continue;
            int32_t ux = px + dx;
            int32_t uy = py + dy;
            if (i32_abs(ux) > eff_r || i32_abs(uy) > eff_r) continue;
            int64_t sc = eval_cov(ctx, ref_feat, cur_feat, ux, uy, has_csbc);
            sum9 += sc;
            cnt9++;
            if (sc > best_sc) {
                best_sc = sc;
                best_x  = ux;
                best_y  = uy;
            }
        }
    }

    *out_vx = best_x;
    *out_vy = best_y;
    *out_best_sc = best_sc;
    if (out_score00) *out_score00 = score_00;
    if (out_sharp_ok) {
        /* Peak must stand above local 3x3 average by at least 12.5% */
        *out_sharp_ok = (best_sc > 0) && ((int64_t)cnt9 * best_sc - sum9 >= best_sc);
    }
}

/* ============================================================================
 * Plan 2: 2x2 Raw Downsampled Pyramid Coarse Search + Fine 3x3 Refine
 * ============================================================================ */
static void build_pyramid_2x2_feat(
    const int16_t *raw, int w, int h, int stride,
    int16_t *out_feat, int *out_pw, int *out_ph)
{
    const int dw = w / 2;
    const int dh = h / 2;
    int32_t box[32 * 32];
    for (int y = 0; y < dh; ++y) {
        const int16_t *r0 = raw + (2 * y + 0) * stride;
        const int16_t *r1 = raw + (2 * y + 1) * stride;
        for (int x = 0; x < dw; ++x) {
            box[y * dw + x] = (int32_t)r0[2 * x] + r0[2 * x + 1] + r1[2 * x] + r1[2 * x + 1];
        }
    }

    /* Simple 3x3 high-pass (4*c - N - S - E - W) >> 3 on downsampled raw */
    const int pw = dw - 2;
    const int ph = dh - 2;
    for (int y = 0; y < ph; ++y) {
        const int32_t *b0 = box + (y + 0) * dw;
        const int32_t *b1 = box + (y + 1) * dw;
        const int32_t *b2 = box + (y + 2) * dw;
        int16_t *dst = out_feat + y * pw;
        for (int x = 0; x < pw; ++x) {
            int32_t lap = (b1[x + 1] << 2) - b0[x + 1] - b2[x + 1] - b1[x] - b1[x + 2];
            int32_t q = (int32_t)tog_sym_round_rshift(lap, 4);
            dst[x] = (int16_t)i32_clamp(q, -127, 127);
        }
    }
    *out_pw = pw;
    *out_ph = ph;
}

static void estimate_plan2_pyramid(
    const TogLandingAcq *la,
    const int16_t *raw_ptr, int roi_w, int roi_h, int raw_stride,
    const int16_t *ref_feat, const int16_t *cur_feat, int fw, int fh,
    int32_t eff_r, bool has_csbc,
    TogEvalCovFn eval_cov, void *ctx,
    int32_t *out_vx, int32_t *out_vy, int64_t *out_best_sc,
    int64_t *out_score00, bool *out_sharp_ok)
{
    int16_t pr[32 * 32], pc[32 * 32];
    int pw = 0, ph = 0, pw2 = 0, ph2 = 0;
    build_pyramid_2x2_feat(la->prev_raw, la->prev_roi_w, la->prev_roi_h, la->prev_roi_w, pr, &pw, &ph);
    build_pyramid_2x2_feat(raw_ptr, roi_w, roi_h, raw_stride, pc, &pw2, &ph2);

    int32_t coarse_r = (eff_r + 1) / 2;
    coarse_r = i32_min(coarse_r, i32_min(pw, ph) / 2);
    if (coarse_r < 1) coarse_r = 1;

    int64_t c_best = -(((int64_t)1) << 60);
    int32_t c_x = 0, c_y = 0;

    for (int32_t dy = -coarse_r; dy <= coarse_r; ++dy) {
        int32_t y1 = i32_max(0, -dy);
        int32_t y2 = i32_min(ph, ph - dy);
        int32_t rh = y2 - y1;
        if (rh < 4) continue;
        for (int32_t dx = -coarse_r; dx <= coarse_r; ++dx) {
            int32_t x1 = i32_max(0, -dx);
            int32_t x2 = i32_min(pw, pw - dx);
            int32_t rw = x2 - x1;
            if (rw < 4) continue;

            int64_t sum_rc = 0;
            for (int32_t y = y1; y < y2; ++y) {
                const int16_t *rrow = pr + y * pw + x1;
                const int16_t *crow = pc + (y + dy) * pw + (x1 + dx);
                for (int32_t k = 0; k < rw; ++k) {
                    sum_rc += (int64_t)((int32_t)rrow[k] * (int32_t)crow[k]);
                }
            }
            int64_t iw = tog_inv_q16(rw);
            int64_t ih = tog_inv_q16(rh);
            int64_t sc = tog_sym_round_rshift(tog_sym_round_rshift(sum_rc * iw, 12) * ih, 12);
            if (sc > c_best) {
                c_best = sc;
                c_x = dx;
                c_y = dy;
            }
        }
    }

    /* Upsample coarse peak x2 and refine in full-res 3x3 (plus check (0,0)) */
    int32_t rx = i32_min(eff_r, fw / 2);
    int32_t ry = i32_min(eff_r, fh / 2);
    int32_t base_x = i32_clamp(c_x * 2, -rx, rx);
    int32_t base_y = i32_clamp(c_y * 2, -ry, ry);

    int64_t score_00 = eval_cov(ctx, ref_feat, cur_feat, 0, 0, has_csbc);
    int64_t best_sc = score_00;
    int32_t best_x = 0, best_y = 0;
    int64_t sum9 = 0;
    int32_t cnt9 = 0;

    for (int32_t dy = -1; dy <= 1; ++dy) {
        for (int32_t dx = -1; dx <= 1; ++dx) {
            int32_t ux = base_x + dx;
            int32_t uy = base_y + dy;
            if (i32_abs(ux) > rx || i32_abs(uy) > ry) continue;
            int64_t sc = eval_cov(ctx, ref_feat, cur_feat, ux, uy, has_csbc);
            sum9 += sc;
            cnt9++;
            if (sc > best_sc) {
                best_sc = sc;
                best_x  = ux;
                best_y  = uy;
            }
        }
    }

    *out_vx = best_x;
    *out_vy = best_y;
    *out_best_sc = best_sc;
    if (out_score00) *out_score00 = score_00;
    if (out_sharp_ok) {
        *out_sharp_ok = (best_sc > 0) && ((cnt9 <= 1) || ((int64_t)cnt9 * best_sc - sum9 >= best_sc));
    }
}

/* ============================================================================
 * Unified Landing Step
 * ============================================================================ */
bool tog_landing_step(
    TogLandingAcq *la,
    const int16_t *raw_ptr, int roi_w, int roi_h, int raw_stride,
    const int16_t *ref_feat, const int16_t *cur_feat, int feat_w, int feat_h,
    bool has_csbc, int32_t csbc_max_lag,
    TogEvalCovFn eval_cov_fn, void *eval_ctx,
    int32_t *out_vx_q8, int32_t *out_vy_q8, bool *out_timed_out)
{
    if (out_timed_out) *out_timed_out = false;
    if (!la || la->state != TOG_LAND_ACQUIRING || !eval_cov_fn) return false;

    int32_t eff_r = la->max_range;
    if (has_csbc && csbc_max_lag > 0 && eff_r > csbc_max_lag) {
        eff_r = csbc_max_lag;
    }
    /* Enforce >= 50% spatial overlap to eliminate small-overlap variance spikes */
    int32_t geom_lim = i32_min(feat_w, feat_h) / 2;
    if (eff_r > geom_lim) eff_r = geom_lim;
    if (eff_r < 1) eff_r = 1;

    if (la->acq_frames == 0 && la->mode == TOG_LANDING_SPARSE_PROBE) {
        build_sparse_probe_schedule(la, eff_r);
    }
    la->acq_frames++;

    int64_t auto_ref = eval_cov_fn(eval_ctx, ref_feat, ref_feat, 0, 0, has_csbc);
    int64_t auto_cur = eval_cov_fn(eval_ctx, cur_feat, cur_feat, 0, 0, has_csbc);

    int32_t meas_vx = 0, meas_vy = 0;
    int64_t meas_sc = -(((int64_t)1) << 60);
    int64_t score_00 = 0;
    bool    has_score00 = false;
    bool    sharp_ok = true;

    if (la->confirm_cnt > 0) {
        /* Already have a candidate velocity: verify locally inside 3x3 around (cand_vx, cand_vy)! */
        int64_t sum9 = 0;
        int32_t cnt9 = 0;
        for (int32_t dy = -1; dy <= 1; ++dy) {
            for (int32_t dx = -1; dx <= 1; ++dx) {
                int32_t ux = la->cand_vx + dx;
                int32_t uy = la->cand_vy + dy;
                if (i32_abs(ux) > eff_r || i32_abs(uy) > eff_r) continue;
                int64_t sc = eval_cov_fn(eval_ctx, ref_feat, cur_feat, ux, uy, has_csbc);
                sum9 += sc;
                cnt9++;
                if (ux == 0 && uy == 0) { score_00 = sc; has_score00 = true; }
                if (sc > meas_sc) {
                    meas_sc = sc;
                    meas_vx = ux;
                    meas_vy = uy;
                }
            }
        }
        sharp_ok = (meas_sc > 0) && ((cnt9 <= 1) || ((int64_t)cnt9 * meas_sc - sum9 >= meas_sc));
    } else if (la->mode == TOG_LANDING_PROJ1D) {
        estimate_plan1_proj1d(la, raw_ptr, roi_w, roi_h, raw_stride,
                              ref_feat, cur_feat, feat_w, feat_h, eff_r, has_csbc,
                              eval_cov_fn, eval_ctx, &meas_vx, &meas_vy, &meas_sc,
                              &score_00, &sharp_ok);
        has_score00 = true;
    } else if (la->mode == TOG_LANDING_PYRAMID && la->has_prev_raw &&
               la->prev_roi_w == roi_w && la->prev_roi_h == roi_h) {
        estimate_plan2_pyramid(la, raw_ptr, roi_w, roi_h, raw_stride,
                               ref_feat, cur_feat, feat_w, feat_h, eff_r, has_csbc,
                               eval_cov_fn, eval_ctx, &meas_vx, &meas_vy, &meas_sc,
                               &score_00, &sharp_ok);
        has_score00 = true;
    } else {
        /* Plan 3: Sparse single-3x3 probe per frame (strictly <=9 evals/frame) */
        if (la->num_probes <= 0) build_sparse_probe_schedule(la, eff_r);
        TogProbePt p = la->probes[la->probe_idx % la->num_probes];
        la->probe_idx++;
        int64_t sum9 = 0;
        int32_t cnt9 = 0;
        for (int32_t dy = -1; dy <= 1; ++dy) {
            for (int32_t dx = -1; dx <= 1; ++dx) {
                int32_t ux = p.dx + dx;
                int32_t uy = p.dy + dy;
                if (i32_abs(ux) > eff_r || i32_abs(uy) > eff_r) continue;
                int64_t sc = eval_cov_fn(eval_ctx, ref_feat, cur_feat, ux, uy, has_csbc);
                sum9 += sc;
                cnt9++;
                if (ux == 0 && uy == 0) { score_00 = sc; has_score00 = true; }
                if (sc > meas_sc) {
                    meas_sc = sc;
                    meas_vx = ux;
                    meas_vy = uy;
                }
            }
        }
        sharp_ok = (meas_sc > 0) && ((cnt9 <= 1) || ((int64_t)cnt9 * meas_sc - sum9 >= meas_sc));
    }

    /* Anti-periodic-sidelobe guard: large lag must also beat origin (0,0) */
    bool beat_origin = true;
    if (i32_abs(meas_vx) > 2 || i32_abs(meas_vy) > 2) {
        if (!has_score00) {
            score_00 = eval_cov_fn(eval_ctx, ref_feat, cur_feat, 0, 0, has_csbc);
        }
        beat_origin = (meas_sc > score_00);
    }

    bool sim_ok = check_similarity(meas_sc, auto_ref, auto_cur, la->sim_thd_q6) && sharp_ok && beat_origin;
    if (sim_ok) {
        if (la->confirm_cnt == 0) {
            la->cand_vx = meas_vx;
            la->cand_vy = meas_vy;
            la->confirm_cnt = 1;
        } else if (i32_abs(meas_vx - la->cand_vx) <= 2 && i32_abs(meas_vy - la->cand_vy) <= 2) {
            la->cand_vx = meas_vx;
            la->cand_vy = meas_vy;
            la->confirm_cnt++;
        } else {
            /* Velocity jumped; restart confirmation at new candidate */
            la->cand_vx = meas_vx;
            la->cand_vy = meas_vy;
            la->confirm_cnt = 1;
        }

        if (la->confirm_cnt >= la->confirm_frames) {
            la->state            = TOG_LAND_IDLE;
            la->total_locks++;
            la->last_lock_frames = la->acq_frames;
            la->last_lock_vx     = la->cand_vx;
            la->last_lock_vy     = la->cand_vy;
            if (out_vx_q8) *out_vx_q8 = la->cand_vx << 8;
            if (out_vy_q8) *out_vy_q8 = la->cand_vy << 8;
            return true;
        }
    } else if (la->confirm_cnt > 0) {
        /* Lost candidate during verification; resume search */
        la->confirm_cnt = 0;
    }

    int32_t eff_timeout = la->max_acq_frames;
    if (la->mode == TOG_LANDING_SPARSE_PROBE && la->num_probes > 0) {
        int32_t min_full = la->num_probes + la->confirm_frames;
        if (eff_timeout < min_full) eff_timeout = min_full;
    }
    if (la->acq_frames >= eff_timeout) {
        la->state = TOG_LAND_IDLE;
        la->total_timeouts++;
        if (out_timed_out) *out_timed_out = true;
    }
    return false;
}
