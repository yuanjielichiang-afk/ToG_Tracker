/*
 * ==============================================================================
 * ToG Tracker C99 Core - Configuration Header
 * ==============================================================================
 * Directly parses cfg/tog_tracker.cfg (Key : Value # Comment) and provides
 * safe production defaults. Zero external dependencies (Pure C99).
 */

#ifndef TOG_CONFIG_H
#define TOG_CONFIG_H

#include <stdint.h>
#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

#define TOG_MAX_ROI_W      64
#define TOG_MAX_ROI_H      64
#define TOG_MAX_PIXELS     (TOG_MAX_ROI_W * TOG_MAX_ROI_H)
#define TOG_MAX_CSBC_LAG   4
#define TOG_MAX_CSBC_SIDE  (2 * TOG_MAX_CSBC_LAG + 1)
#define TOG_MAX_CSBC_GRID  (TOG_MAX_CSBC_SIDE * TOG_MAX_CSBC_SIDE)
#define TOG_MAX_CSBC_PAIRS ((TOG_MAX_CSBC_GRID + 1) / 2)

typedef enum {
    TOG_FPN_NONE       = 0,
    TOG_FPN_CSBC       = 1,
    TOG_FPN_PIXEL_MED3 = 2  /* Online decorrelated 3-frame median + Huber +-1 DN pixel FPN */
} TogFpnMode;

typedef enum {
    TOG_FILTER_BANDPASS3X7    = 0,
    TOG_FILTER_CORNER3X3      = 1,
    TOG_FILTER_BOX2_SADDLE3   = 2,
    TOG_FILTER_OPTNAVI_CTRL   = 3,
    TOG_FILTER_BANDPASS3X7_R0 = 4,
    TOG_FILTER_BOX2_LAP4      = 5,
    TOG_FILTER_BOX2_LAP8      = 6,
    TOG_FILTER_DOG5X5_ZN      = 7,
    TOG_FILTER_WIDE_DOG5X5    = 8
} TogFilterType;

typedef enum {
    TOG_SUBPEL_PARABOLIC_2D              = 0,  /* CLZ S13 full 2D parabolic */
    TOG_SUBPEL_PARABOLIC_2D_DECOMP       = 1,  /* 2602 tier-3 decomp (legacy min guard) */
    TOG_SUBPEL_PARABOLIC_2D_APPROX       = 2,  /* 2602 tier-2 Gauss-Seidel */
    TOG_SUBPEL_PARABOLIC_1D_PROJ         = 3,  /* 2602 tier-1 1D proj */
    TOG_SUBPEL_OPTNAVI_3X3               = 4,  /* legacy 3x3 1D control */
    TOG_SUBPEL_PARABOLIC_2D_DECOMP_MAX_Q6 = 5, /* decomp_max Q.6 (M=max(d_x,d_y)) */
    TOG_SUBPEL_PARABOLIC_2D_DECOMP_MAX_Q7 = 6, /* decomp_max Q.7 (M=max(d_x,d_y)) */
    TOG_SUBPEL_PARABOLIC_2D_DECOMP_MAX_Q8 = 7, /* decomp_max Q.8 (M=max(d_x,d_y)) */
    TOG_SUBPEL_PARABOLIC_2D_CLZ_S9        = 8, /* CLZ S9  (9x9 mul, det S20) */
    TOG_SUBPEL_PARABOLIC_2D_CLZ_S10       = 9, /* CLZ S10 (10x10 mul, det S22) */
    TOG_SUBPEL_PARABOLIC_2D_CLZ_S11       = 10,/* CLZ S11 (11x11 mul, det S24) */
    TOG_SUBPEL_PARABOLIC_2D_CLZ_S7        = 11,/* CLZ S7  (6-cyc 0-mul shift-add / 7x7, det S16) */
    TOG_SUBPEL_PARABOLIC_2D_CLZ_S8        = 12 /* CLZ S8  (8x8 mul / 7-cyc shift-add, det S18) */
} TogSubpixelMode;

typedef enum {
    TOG_AE_SCALAR_NONE    = 0,
    TOG_AE_SCALAR_RAW_SUM = 1
} TogAeScalarMode;

typedef enum {
    TOG_ONLINE_CSBC_OFF              = 0,
    TOG_ONLINE_CSBC_ADAPT            = 1,
    TOG_ONLINE_CSBC_COLD             = 2,
    TOG_ONLINE_CSBC_ZERO_ANCHOR_COLD = 3,
    TOG_ONLINE_CSBC_MINI_ANCHOR_COLD = 4,
    TOG_ONLINE_CSBC_LIFECYCLE_0A     = 5
} TogOnlineCsbcMode;

typedef enum {
    TOG_SURFACE_MANUAL = 0,
    TOG_SURFACE_AUTO   = 1
} TogSurfaceMode;

typedef enum {
    TOG_SURFACE_GLASS = 0,
    TOG_SURFACE_DESK  = 1
} TogSurfaceType;

typedef enum {
    TOG_CPI_MODE_RATIO_Q16  = 0, /* Exact Q.16 fixed-point ratio + remainder accumulator */
    TOG_CPI_MODE_SMOOTH_IIR = 1, /* Ratio Q.16 + fixed output IIR smoothing with remainder */
    TOG_CPI_MODE_RAW_SUBPEL = 2, /* Direct subpixel output (Q.subpel_out_bit) when CPI==0 */
    TOG_CPI_MODE_AUTO_IIR   = 3  /* CPI-adaptive IIR (0 shift <800, >>1 <2400, >>2 >=2400, 0 drift) */
} TogCpiScalingMode;

typedef enum {
    TOG_LANDING_OFF          = 0, /* Disabled (default; bit-exact with offline Python) */
    TOG_LANDING_PROJ1D       = 1, /* Plan 1: Dual-axis 1D projection + Top-2x2 2D verify */
    TOG_LANDING_PYRAMID      = 2, /* Plan 2: 2x2 raw downsampled pyramid + 3x3 refine */
    TOG_LANDING_SPARSE_PROBE = 3  /* Plan 3: Cross-frame history + spiral probe (<=9 evals/f) */
} TogLandingMode;

typedef struct {
    /* 0. Mode & FPN */
    TogFpnMode        fpn_mode;

    /* 1. Sensor / ROI */
    int32_t           valid_x0;
    int32_t           valid_y0;
    int32_t           valid_w;
    int32_t           valid_h;
    int32_t           raw_shrink_bit;

    /* 2. Filter / Feature Map */
    TogFilterType     filter_type;
    int32_t           feature_bits;
    int32_t           feature_shift;
    int32_t           corner_flat_bias;
    bool              col_row_demean;         /* 0=off (bit-exact); 1=0-SRAM per-frame 1D col+row FPN cancellation */

    /* 3. Search / Predictor / Keyframe */
    int32_t           search_radius;          /* 1 => 3x3 */
    int32_t           subpixel_scale;         /* default 32 => subpel_bit = 5 */
    TogSubpixelMode   subpixel_mode;
    bool              subpel_clamp63;         /* decomp: clamp x0/y0/kx/ky to [-63,+63] */
    int32_t           subpel_den_damp_q12;    /* decomp: denominator damping in Q.12 (0=off) */
    bool              recenter_hill_climb;    /* recenter: optional 1-step integer hill-climb */
    bool              zero_mean_cov;
    int32_t           max_phys_v_q8;          /* default 4.0 * 256 = 1024 */
    int32_t           max_accel_q8;           /* default 4.0 * 256 = 1024 */
    int32_t           coast_decay_interval;   /* default 0 */
    int32_t           max_coast_frames;       /* default 0=unlimited (bit-exact); >0 caps runaway skating */
    int32_t           coast_sharp_thd_q8;     /* default 128 */
    int32_t           coast_sim_thd_q8;       /* default 0 (bit-exact); >0 enforces best_score/cur_var >= thd/256 against textureless noise drift */
    int32_t           coast_ridge_thd_q8;     /* default 0 (bit-exact); >0 enforces 4*det(H)/tr(H)^2 >= thd/256 against 1D parallel-line aperture jumps */
    int32_t           coast_exit_count;       /* default 1 */
    int32_t           keyframe_dist_q8;       /* default 2.5 * 256 = 640 */
    int32_t           squal_th_int;           /* default 5 */

    /* 4. Stage C (AE Scalar & Online CSBC) */
    TogAeScalarMode   ae_scalar_mode;
    TogOnlineCsbcMode online_csbc_mode;
    int32_t           csbc_decorr_px_q8;      /* default 24.0 * 256 = 6144 */
    int32_t           csbc_adapt_shift;       /* default 6 */
    int32_t           csbc_warmup_min;        /* default 6 */
    int32_t           csbc_max_lag;           /* default 4 */
    int32_t           csbc_scan_lags_per_frame; /* default 2 for real-time / 0 for burst */
    int32_t           zero_anchor_init_samples; /* default 1 */
    bool              csbc_cold_robust;         /* 0=bit-exact legacy cold; 1=anti-poison downward floor + anti-deadlock */

    /* 5. Stage D (Auto Surface Classifier FSM) */
    TogSurfaceMode    surface_mode;
    TogSurfaceType    initial_surface;
    int32_t           desk_enter_var_q8;      /* default 350000 */
    int32_t           desk_enter_min_quad_act;/* default 140 */
    int32_t           glass_enter_core_e;     /* default 6000 */
    int32_t           surface_debounce;       /* default 24 */

    /* 6. Output Post-Processing (Q.8 exact remainder) */
    int32_t           sup_jtr_mode;           /* 0=off, 1=on */
    int32_t           sup_jtr_in_thd_q8;      /* default 48 */
    int32_t           sup_jtr_out_thd_q8;     /* default 48 */
    int32_t           sup_jtr_in_count;       /* default 10 */
    int32_t           hyster_mode;            /* 0=off, 1=indep, 2=dep_diag */
    int32_t           hyster_step_thd_q8;     /* default 32 */
    int32_t           hyster_diag_min_len_q8; /* default 64 */

    /* 7. Real-Time DLL Output & Independent CPI Scaling */
    TogCpiScalingMode cpi_scaling_mode;       /* default RATIO_Q16 */
    int32_t           cpi_out_iir_shift;      /* for SMOOTH_IIR mode, 0=off */
    int32_t           cpi_auto_iir_thd0;      /* default 800 CPI (below => shift 0) */
    int32_t           cpi_auto_iir_thd1;      /* default 2400 CPI (above => shift 2) */
    int32_t           sensor_pitch_um;        /* default 30 um -> 846.67 native px/in */
    int32_t           invert_axis_x;          /* 0=normal, 1=negate dx */
    int32_t           invert_axis_y;          /* 0=normal, 1=negate dy */
    int32_t           swap_axis_xy;           /* 0=normal, 1=swap x/y */

    /* 8. High-Speed Landing Velocity Acquisition (Gaming Skating Guard) */
    TogLandingMode    landing_pred_mode;      /* 0=off, 1=proj1d, 2=pyramid, 3=sparse_probe */
    int32_t           landing_max_range;      /* max search radius in px (default 14) */
    int32_t           landing_confirm_frames; /* consecutive consistent frames (default 2) */
    int32_t           landing_sim_thd_q6;     /* similarity threshold in Q.6 (default 20) */
    int32_t           landing_max_frames;     /* timeout frames before fallback (default 24) */
} TogConfig;

/* Initialize TogConfig with verified ToG defaults (safe for live online testing). */
void tog_config_set_defaults(TogConfig *cfg);

/*
 * Parse a Key : Value # Comment file (same format as cfg/tog_tracker.cfg).
 * Unknown keys are safely ignored so Python-only keys never cause failure.
 * Returns true if the file was opened and parsed, false otherwise (defaults kept).
 */
bool tog_config_load_file(TogConfig *cfg, const char *cfg_path);

#ifdef __cplusplus
}
#endif

#endif /* TOG_CONFIG_H */
