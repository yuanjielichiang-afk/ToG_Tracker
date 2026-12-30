/*
 * ==============================================================================
 * ToG Tracker C99 Core - Config Parser (Key : Value # Comment)
 * ==============================================================================
 */

#include "tog_config.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <ctype.h>

static char *trim_whitespace(char *s) {
    while (*s && isspace((unsigned char)*s)) s++;
    size_t len = strlen(s);
    while (len > 0 && isspace((unsigned char)s[len - 1])) {
        s[--len] = '\0';
    }
    return s;
}

static bool streq_ci(const char *a, const char *b) {
    while (*a && *b) {
        if (tolower((unsigned char)*a) != tolower((unsigned char)*b)) {
            return false;
        }
        a++;
        b++;
    }
    return (*a == '\0' && *b == '\0');
}

static void first_token(const char *val, char *buf, size_t buf_sz) {
    size_t i = 0;
    while (*val && isspace((unsigned char)*val)) val++;
    while (*val && !isspace((unsigned char)*val) && i + 1 < buf_sz) {
        buf[i++] = *val++;
    }
    buf[i] = '\0';
}

static int32_t parse_q8_float(const char *tok, int32_t fallback_q8) {
    char *end = NULL;
    double v = strtod(tok, &end);
    if (end == tok) return fallback_q8;
    double scaled = v * 256.0;
    return (int32_t)(scaled >= 0.0 ? (scaled + 0.5) : (scaled - 0.5));
}

void tog_config_set_defaults(TogConfig *cfg) {
    if (!cfg) return;
    memset(cfg, 0, sizeof(*cfg));

    cfg->fpn_mode                 = TOG_FPN_CSBC;

    cfg->valid_x0                 = 0;
    cfg->valid_y0                 = 0;
    cfg->valid_w                  = 0;
    cfg->valid_h                  = 0;
    cfg->raw_shrink_bit           = 0;

    cfg->filter_type              = TOG_FILTER_BANDPASS3X7;
    cfg->feature_bits             = 4;
    cfg->feature_shift            = 8;
    cfg->corner_flat_bias         = 2;
    cfg->col_row_demean           = false;

    cfg->search_radius            = 1;
    cfg->subpixel_scale           = 32;
    cfg->subpixel_mode            = TOG_SUBPEL_PARABOLIC_2D_CLZ_S9;
    cfg->subpel_clamp63           = false;
    cfg->subpel_den_damp_q12      = 0;
    cfg->recenter_hill_climb      = false;
    cfg->zero_mean_cov            = true;
    cfg->max_phys_v_q8            = 4 * 256;
    cfg->max_accel_q8             = 4 * 256;
    cfg->coast_decay_interval     = 0;
    cfg->max_coast_frames         = 0;
    cfg->coast_sharp_thd_q8       = 128;
    cfg->coast_sim_thd_q8         = 0;
    cfg->coast_ridge_thd_q8       = 0;
    cfg->coast_exit_count         = 1;
    cfg->keyframe_dist_q8         = 640; /* 2.5 px */
    cfg->squal_th_int             = 5;

    /* Real-time safe defaults for online mouse testing */
    cfg->ae_scalar_mode           = TOG_AE_SCALAR_RAW_SUM;
    cfg->online_csbc_mode         = TOG_ONLINE_CSBC_COLD;
    cfg->csbc_decorr_px_q8        = 24 * 256;
    cfg->csbc_adapt_shift         = 6;
    cfg->csbc_warmup_min          = 6;
    cfg->csbc_max_lag             = 4;
    cfg->csbc_scan_lags_per_frame = 2;
    cfg->zero_anchor_init_samples = 1;
    cfg->csbc_cold_robust         = false;

    cfg->surface_mode             = TOG_SURFACE_AUTO;
    cfg->initial_surface          = TOG_SURFACE_GLASS;
    cfg->desk_enter_var_q8        = 350000;
    cfg->desk_enter_min_quad_act  = 140;
    cfg->glass_enter_core_e       = 6000;
    cfg->surface_debounce         = 24;

    cfg->sup_jtr_mode             = 0;
    cfg->sup_jtr_in_thd_q8        = 48;
    cfg->sup_jtr_out_thd_q8       = 48;
    cfg->sup_jtr_in_count         = 10;
    cfg->hyster_mode              = 0;
    cfg->hyster_step_thd_q8       = 32;
    cfg->hyster_diag_min_len_q8   = 64;

    cfg->cpi_scaling_mode         = TOG_CPI_MODE_RATIO_Q16;
    cfg->cpi_out_iir_shift        = 0;
    cfg->cpi_auto_iir_thd0        = 800;
    cfg->cpi_auto_iir_thd1        = 2400;
    cfg->sensor_pitch_um          = 30;
    /* Align sign convention with legacy OptNavi (mouse motion = -image texture shift) */
    cfg->invert_axis_x            = 1;
    cfg->invert_axis_y            = 1;
    cfg->swap_axis_xy             = 0;

    cfg->landing_pred_mode        = TOG_LANDING_OFF;
    cfg->landing_max_range        = 16;
    cfg->landing_confirm_frames   = 2;
    cfg->landing_sim_thd_q6       = 22;
    cfg->landing_max_frames       = 24;
}

bool tog_config_load_file(TogConfig *cfg, const char *cfg_path) {
    if (!cfg || !cfg_path || !cfg_path[0]) {
        return false;
    }
    FILE *fp = fopen(cfg_path, "r");
    if (!fp) {
        return false;
    }

    char line[512];
    while (fgets(line, (int)sizeof(line), fp)) {
        char *comment = strchr(line, '#');
        if (comment) *comment = '\0';

        char *trimmed = trim_whitespace(line);
        if (!trimmed[0]) continue;

        char *colon = strchr(trimmed, ':');
        if (!colon) continue;

        *colon = '\0';
        char *key = trim_whitespace(trimmed);
        char *val = trim_whitespace(colon + 1);
        if (!key[0] || !val[0]) continue;

        char tok[128];
        first_token(val, tok, sizeof(tok));
        if (!tok[0]) continue;

        if (strcmp(key, "ValidRegion") == 0) {
            /* Replace commas with spaces and parse 4 ints */
            char tmp[128];
            strncpy(tmp, val, sizeof(tmp) - 1);
            tmp[sizeof(tmp) - 1] = '\0';
            for (char *p = tmp; *p; ++p) {
                if (*p == ',') *p = ' ';
            }
            int x0 = 0, y0 = 0, w = 0, h = 0;
            if (sscanf(tmp, "%d %d %d %d", &x0, &y0, &w, &h) == 4) {
                cfg->valid_x0 = x0;
                cfg->valid_y0 = y0;
                cfg->valid_w  = w;
                cfg->valid_h  = h;
            }
        } else if (strcmp(key, "FpnMode") == 0) {
            if (streq_ci(tok, "csbc"))            cfg->fpn_mode = TOG_FPN_CSBC;
            else if (streq_ci(tok, "none"))       cfg->fpn_mode = TOG_FPN_NONE;
            else if (streq_ci(tok, "pixel_med3")) cfg->fpn_mode = TOG_FPN_PIXEL_MED3;
        } else if (strcmp(key, "RawShrinkBit") == 0) {
            cfg->raw_shrink_bit = atoi(tok);
        } else if (strcmp(key, "FilterType") == 0) {
            if (streq_ci(tok, "bandpass3x7"))         cfg->filter_type = TOG_FILTER_BANDPASS3X7;
            else if (streq_ci(tok, "bandpass3x7_r0")) cfg->filter_type = TOG_FILTER_BANDPASS3X7_R0;
            else if (streq_ci(tok, "box2_lap4"))      cfg->filter_type = TOG_FILTER_BOX2_LAP4;
            else if (streq_ci(tok, "box2_lap8"))      cfg->filter_type = TOG_FILTER_BOX2_LAP8;
            else if (streq_ci(tok, "dog5x5_zn"))      cfg->filter_type = TOG_FILTER_DOG5X5_ZN;
            else if (streq_ci(tok, "wide_dog5x5"))    cfg->filter_type = TOG_FILTER_WIDE_DOG5X5;
            else if (streq_ci(tok, "corner3x3"))      cfg->filter_type = TOG_FILTER_CORNER3X3;
            else if (streq_ci(tok, "box2_saddle3"))   cfg->filter_type = TOG_FILTER_BOX2_SADDLE3;
            else if (streq_ci(tok, "optnavi_ctrl"))   cfg->filter_type = TOG_FILTER_OPTNAVI_CTRL;
        } else if (strcmp(key, "FeatureBits") == 0) {
            cfg->feature_bits = atoi(tok);
        } else if (strcmp(key, "FeatureShift") == 0) {
            cfg->feature_shift = atoi(tok);
        } else if (strcmp(key, "CornerFlatBias") == 0) {
            cfg->corner_flat_bias = atoi(tok);
        } else if (strcmp(key, "ColRowDemean") == 0) {
            cfg->col_row_demean = (atoi(tok) != 0 || streq_ci(tok, "true") || streq_ci(tok, "on"));
        } else if (strcmp(key, "SearchRadius") == 0) {
            cfg->search_radius = atoi(tok);
        } else if (strcmp(key, "SubpixelMode") == 0) {
            if (streq_ci(tok, "parabolic_2d"))                       cfg->subpixel_mode = TOG_SUBPEL_PARABOLIC_2D;
            else if (streq_ci(tok, "parabolic_2d_decomp"))           cfg->subpixel_mode = TOG_SUBPEL_PARABOLIC_2D_DECOMP;
            else if (streq_ci(tok, "parabolic_2d_decomp_max_q6"))    cfg->subpixel_mode = TOG_SUBPEL_PARABOLIC_2D_DECOMP_MAX_Q6;
            else if (streq_ci(tok, "parabolic_2d_decomp_max_q7"))    cfg->subpixel_mode = TOG_SUBPEL_PARABOLIC_2D_DECOMP_MAX_Q7;
            else if (streq_ci(tok, "parabolic_2d_decomp_max_q8"))    cfg->subpixel_mode = TOG_SUBPEL_PARABOLIC_2D_DECOMP_MAX_Q8;
            else if (streq_ci(tok, "parabolic_2d_clz_s7"))           cfg->subpixel_mode = TOG_SUBPEL_PARABOLIC_2D_CLZ_S7;
            else if (streq_ci(tok, "parabolic_2d_clz_s8"))           cfg->subpixel_mode = TOG_SUBPEL_PARABOLIC_2D_CLZ_S8;
            else if (streq_ci(tok, "parabolic_2d_clz_s9"))           cfg->subpixel_mode = TOG_SUBPEL_PARABOLIC_2D_CLZ_S9;
            else if (streq_ci(tok, "parabolic_2d_clz_s10"))          cfg->subpixel_mode = TOG_SUBPEL_PARABOLIC_2D_CLZ_S10;
            else if (streq_ci(tok, "parabolic_2d_clz_s11"))          cfg->subpixel_mode = TOG_SUBPEL_PARABOLIC_2D_CLZ_S11;
            else if (streq_ci(tok, "parabolic_2d_approx"))           cfg->subpixel_mode = TOG_SUBPEL_PARABOLIC_2D_APPROX;
            else if (streq_ci(tok, "parabolic_1d_proj"))             cfg->subpixel_mode = TOG_SUBPEL_PARABOLIC_1D_PROJ;
            else if (streq_ci(tok, "optnavi_3x3"))                   cfg->subpixel_mode = TOG_SUBPEL_OPTNAVI_3X3;
        } else if (strcmp(key, "SubpelClamp63") == 0) {
            cfg->subpel_clamp63 = (atoi(tok) != 0 || streq_ci(tok, "true") || streq_ci(tok, "on"));
        } else if (strcmp(key, "SubpelDenDampQ12") == 0) {
            int d = atoi(tok);
            cfg->subpel_den_damp_q12 = (d > 0) ? d : 0;
        } else if (strcmp(key, "RecenterHillClimb") == 0) {
            cfg->recenter_hill_climb = (atoi(tok) != 0 || streq_ci(tok, "true") || streq_ci(tok, "on"));
        } else if (strcmp(key, "ZeroMeanCov") == 0) {
            cfg->zero_mean_cov = (atoi(tok) != 0 || streq_ci(tok, "true"));
        } else if (strcmp(key, "MaxPhysV") == 0) {
            cfg->max_phys_v_q8 = parse_q8_float(tok, cfg->max_phys_v_q8);
        } else if (strcmp(key, "MaxAccel") == 0) {
            cfg->max_accel_q8 = parse_q8_float(tok, cfg->max_accel_q8);
        } else if (strcmp(key, "CoastDecayInterval") == 0) {
            cfg->coast_decay_interval = atoi(tok);
        } else if (strcmp(key, "MaxCoastFrames") == 0) {
            cfg->max_coast_frames = atoi(tok);
        } else if (strcmp(key, "CoastSharpThdQ8") == 0) {
            cfg->coast_sharp_thd_q8 = atoi(tok);
        } else if (strcmp(key, "CoastSimThdQ8") == 0) {
            cfg->coast_sim_thd_q8 = atoi(tok);
        } else if (strcmp(key, "CoastRidgeThdQ8") == 0) {
            cfg->coast_ridge_thd_q8 = atoi(tok);
        } else if (strcmp(key, "CoastExitCount") == 0) {
            cfg->coast_exit_count = atoi(tok);
        } else if (strcmp(key, "KeyframeDist") == 0) {
            cfg->keyframe_dist_q8 = parse_q8_float(tok, cfg->keyframe_dist_q8);
        } else if (strcmp(key, "AeScalarMode") == 0) {
            if (streq_ci(tok, "raw_sum"))   cfg->ae_scalar_mode = TOG_AE_SCALAR_RAW_SUM;
            else if (streq_ci(tok, "none")) cfg->ae_scalar_mode = TOG_AE_SCALAR_NONE;
        } else if (strcmp(key, "OnlineCsbcMode") == 0) {
            if (streq_ci(tok, "off"))                   cfg->online_csbc_mode = TOG_ONLINE_CSBC_OFF;
            else if (streq_ci(tok, "adapt"))            cfg->online_csbc_mode = TOG_ONLINE_CSBC_ADAPT;
            else if (streq_ci(tok, "cold"))             cfg->online_csbc_mode = TOG_ONLINE_CSBC_COLD;
            else if (streq_ci(tok, "zero_anchor_cold")) cfg->online_csbc_mode = TOG_ONLINE_CSBC_ZERO_ANCHOR_COLD;
            else if (streq_ci(tok, "mini_anchor_cold")) cfg->online_csbc_mode = TOG_ONLINE_CSBC_MINI_ANCHOR_COLD;
            else if (streq_ci(tok, "lifecycle_0a"))     cfg->online_csbc_mode = TOG_ONLINE_CSBC_LIFECYCLE_0A;
        } else if (strcmp(key, "CsbcDecorrPx") == 0) {
            cfg->csbc_decorr_px_q8 = parse_q8_float(tok, cfg->csbc_decorr_px_q8);
        } else if (strcmp(key, "CsbcAdaptShift") == 0) {
            cfg->csbc_adapt_shift = atoi(tok);
        } else if (strcmp(key, "CsbcWarmupMin") == 0) {
            cfg->csbc_warmup_min = atoi(tok);
        } else if (strcmp(key, "CsbcScanLagsPerFrame") == 0) {
            cfg->csbc_scan_lags_per_frame = atoi(tok);
        } else if (strcmp(key, "ZeroAnchorInitSamples") == 0) {
            cfg->zero_anchor_init_samples = atoi(tok);
        } else if (strcmp(key, "CsbcColdRobust") == 0) {
            cfg->csbc_cold_robust = (atoi(tok) != 0 || streq_ci(tok, "true") || streq_ci(tok, "on"));
        } else if (strcmp(key, "SurfaceMode") == 0) {
            if (streq_ci(tok, "auto"))        cfg->surface_mode = TOG_SURFACE_AUTO;
            else if (streq_ci(tok, "manual")) cfg->surface_mode = TOG_SURFACE_MANUAL;
        } else if (strcmp(key, "InitialSurface") == 0) {
            if (streq_ci(tok, "desk"))        cfg->initial_surface = TOG_SURFACE_DESK;
            else if (streq_ci(tok, "glass"))  cfg->initial_surface = TOG_SURFACE_GLASS;
        } else if (strcmp(key, "DeskEnterVarQ8") == 0) {
            cfg->desk_enter_var_q8 = atoi(tok);
        } else if (strcmp(key, "DeskEnterMinQuadAct") == 0) {
            cfg->desk_enter_min_quad_act = atoi(tok);
        } else if (strcmp(key, "GlassEnterCoreE") == 0) {
            cfg->glass_enter_core_e = atoi(tok);
        } else if (strcmp(key, "SurfaceDebounce") == 0) {
            cfg->surface_debounce = atoi(tok);
        } else if (strcmp(key, "SupJtrMode") == 0) {
            cfg->sup_jtr_mode = atoi(tok);
        } else if (strcmp(key, "SupJtrInThdQ8") == 0) {
            cfg->sup_jtr_in_thd_q8 = atoi(tok);
        } else if (strcmp(key, "SupJtrOutThdQ8") == 0) {
            cfg->sup_jtr_out_thd_q8 = atoi(tok);
        } else if (strcmp(key, "SupJtrInCount") == 0) {
            cfg->sup_jtr_in_count = atoi(tok);
        } else if (strcmp(key, "HysterMode") == 0) {
            cfg->hyster_mode = atoi(tok);
        } else if (strcmp(key, "HysterStepThdQ8") == 0) {
            cfg->hyster_step_thd_q8 = atoi(tok);
        } else if (strcmp(key, "HysterDiagMinLenQ8") == 0) {
            cfg->hyster_diag_min_len_q8 = atoi(tok);
        } else if (strcmp(key, "CpiScalingMode") == 0) {
            if (streq_ci(tok, "ratio_q16"))       cfg->cpi_scaling_mode = TOG_CPI_MODE_RATIO_Q16;
            else if (streq_ci(tok, "smooth_iir")) cfg->cpi_scaling_mode = TOG_CPI_MODE_SMOOTH_IIR;
            else if (streq_ci(tok, "raw_subpel")) cfg->cpi_scaling_mode = TOG_CPI_MODE_RAW_SUBPEL;
            else if (streq_ci(tok, "auto_iir"))   cfg->cpi_scaling_mode = TOG_CPI_MODE_AUTO_IIR;
        } else if (strcmp(key, "CpiOutIirShift") == 0) {
            cfg->cpi_out_iir_shift = atoi(tok);
        } else if (strcmp(key, "CpiAutoIirThd0") == 0) {
            cfg->cpi_auto_iir_thd0 = atoi(tok);
        } else if (strcmp(key, "CpiAutoIirThd1") == 0) {
            cfg->cpi_auto_iir_thd1 = atoi(tok);
        } else if (strcmp(key, "SensorPitchUm") == 0) {
            int p = atoi(tok);
            if (p > 0) cfg->sensor_pitch_um = p;
        } else if (strcmp(key, "InvertAxisX") == 0) {
            cfg->invert_axis_x = atoi(tok);
        } else if (strcmp(key, "InvertAxisY") == 0) {
            cfg->invert_axis_y = atoi(tok);
        } else if (strcmp(key, "SwapAxisXY") == 0) {
            cfg->swap_axis_xy = atoi(tok);
        } else if (strcmp(key, "LandingPredMode") == 0) {
            if (streq_ci(tok, "off") || strcmp(tok, "0") == 0)              cfg->landing_pred_mode = TOG_LANDING_OFF;
            else if (streq_ci(tok, "proj1d") || strcmp(tok, "1") == 0)      cfg->landing_pred_mode = TOG_LANDING_PROJ1D;
            else if (streq_ci(tok, "pyramid") || strcmp(tok, "2") == 0)     cfg->landing_pred_mode = TOG_LANDING_PYRAMID;
            else if (streq_ci(tok, "sparse_probe") || strcmp(tok, "3") == 0) cfg->landing_pred_mode = TOG_LANDING_SPARSE_PROBE;
        } else if (strcmp(key, "LandingMaxRange") == 0) {
            cfg->landing_max_range = atoi(tok);
        } else if (strcmp(key, "LandingConfirmFrames") == 0) {
            cfg->landing_confirm_frames = atoi(tok);
        } else if (strcmp(key, "LandingSimThdQ6") == 0) {
            cfg->landing_sim_thd_q6 = atoi(tok);
        } else if (strcmp(key, "LandingMaxFrames") == 0) {
            cfg->landing_max_frames = atoi(tok);
        }
    }

    fclose(fp);
    return true;
}
