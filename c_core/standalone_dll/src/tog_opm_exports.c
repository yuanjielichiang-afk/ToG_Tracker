/*
 * ==============================================================================
 * ToG Standalone DLL - Zero-Dependency Drop-In libnavi.dll (37 C ABI Exports)
 * ==============================================================================
 * Plan B standalone implementation:
 *   - 0 OpenCV dependency, 0 legacy C:\git source dependency (~150 KB single DLL)
 *   - 100% bit-true ToG_Tracker c_core + independent tog_cpi + tog_ae + tog_lift
 *   - Accepts both unified single-file cfg and split optmouse.cfg + TogConfigFile
 *   - Optional zero-overhead startup & periodic live diagnostic probe (TogDiagLog)
 */

#include "tog_opm_abi.h"
#include "tog_bridge.h"
#include "tog_ae.h"
#include "tog_lift.h"
#include "tog_power.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <ctype.h>

#define TOG_PATH_MAX 512

struct OpmHandler {
    bool               initialized;
    OpmMsgLevel        verbosity;
    void              *msg_ctx;
    OpmLoggingCallback msg_fnc;

    /* App-level parameters mirrored to OpmAppParam */
    char        input_file[TOG_PATH_MAX];
    char        out_keyname[TOG_PATH_MAX];
    char        cfg_file_path[TOG_PATH_MAX];
    char        tog_cfg_file[TOG_PATH_MAX];
    char        diag_log_path[TOG_PATH_MAX];
    bool        is_track_out;
    int         frame_num;
    int         frame_skip;
    int         frame_id_start;
    int         frames_to_encode;
    bool        show_version;
    bool        show_help;
    OpmPlotMode plot_mode;

    /* Raw image format & ROI */
    int32_t org_width;
    int32_t org_height;
    int32_t bit_depth;
    int32_t valid_x0, valid_y0, valid_w, valid_h;
    int32_t raw_shrink_bit;
    int32_t min_subpel_bit;
    int32_t cpi_x, cpi_y;
    int32_t frame_rate;

    /* AE/AG callbacks */
    OpmWriteExpoCallback wr_expo;
    OpmWriteGainCallback wr_gain;
    OpmReadExpoCallback  rd_expo;
    OpmReadGainCallback  rd_gain;

    /* Subsystems (100% owned in ToG_Tracker) */
    TogAeConfig     ae_cfg;
    TogLiftConfig   lift_cfg;
    TogPowerConfig  power_cfg;
    TogAeController ae;
    TogLiftDetector lift;
    TogPowerManager power;
    TogBridge       bridge;
    TogBridgeOutput last_out;
    int32_t         sleep_dn_time[3];
    int32_t         sleep_dn_unit[3];
    int32_t         run_to_slp_prd;
    int32_t         run_to_slp_unit;

    /* Runtime stats & diagnostic probe */
    int32_t  n_frames;
    uint32_t bad_frames;
    int32_t  bad_recover_cnt;
    bool     last_lifted;
    int32_t  latch_period;
    int32_t  latch_lift_cnt;
    FILE    *diag_fp;
    char     last_error[256];
    char     info_buf[512];
};

static void opm_log(OpmHandler *h, int level, const char *fmt, ...) {
    if (!h || !h->msg_fnc) return;
    va_list ap;
    va_start(ap, fmt);
    h->msg_fnc(h->msg_ctx, level, fmt, ap);
    va_end(ap);
}

static char *trim_ws(char *s) {
    while (*s && isspace((unsigned char)*s)) s++;
    size_t len = strlen(s);
    while (len > 0 && isspace((unsigned char)s[len - 1])) s[--len] = '\0';
    return s;
}

static bool streq_ci(const char *a, const char *b) {
    while (*a && *b) {
        if (tolower((unsigned char)*a) != tolower((unsigned char)*b)) return false;
        a++; b++;
    }
    return (*a == '\0' && *b == '\0');
}

static void first_tok(const char *val, char *dst, size_t cap) {
    size_t i = 0;
    while (*val && isspace((unsigned char)*val)) val++;
    while (*val && !isspace((unsigned char)*val) && i + 1 < cap) dst[i++] = *val++;
    dst[i] = '\0';
}

static int parse_int_list(const char *val, int *out, int max_n) {
    char tmp[256];
    strncpy(tmp, val, sizeof(tmp) - 1);
    tmp[sizeof(tmp) - 1] = '\0';
    for (char *p = tmp; *p; ++p) {
        if (*p == ',' || *p == 'x' || *p == 'X') *p = ' ';
    }
    int n = 0;
    char *p = tmp;
    while (*p && n < max_n) {
        while (*p && isspace((unsigned char)*p)) p++;
        if (!*p) break;
        char *end = NULL;
        long v = strtol(p, &end, 10);
        if (end == p) break;
        out[n++] = (int)v;
        p = end;
    }
    return n;
}

static void resolve_relative_to_cfg(const char *base_cfg, const char *rel_path, char *out_path, size_t out_cap) {
    if (!rel_path || !rel_path[0]) {
        out_path[0] = '\0';
        return;
    }
    /* First check if directly openable */
    FILE *chk = fopen(rel_path, "r");
    if (chk) {
        fclose(chk);
        strncpy(out_path, rel_path, out_cap - 1);
        out_path[out_cap - 1] = '\0';
        return;
    }
    if (base_cfg && base_cfg[0]) {
        const char *slash1 = strrchr(base_cfg, '\\');
        const char *slash2 = strrchr(base_cfg, '/');
        const char *slash = (slash1 > slash2) ? slash1 : slash2;
        if (slash) {
            size_t dir_len = (size_t)(slash - base_cfg + 1);
            if (dir_len + strlen(rel_path) + 1 < out_cap) {
                memcpy(out_path, base_cfg, dir_len);
                strcpy(out_path + dir_len, rel_path);
                return;
            }
        }
    }
    strncpy(out_path, rel_path, out_cap - 1);
    out_path[out_cap - 1] = '\0';
}

static void copy_path_val(const char *val, char *dst, size_t cap) {
    char tmp[TOG_PATH_MAX];
    strncpy(tmp, val, sizeof(tmp) - 1);
    tmp[sizeof(tmp) - 1] = '\0';
    char *s = trim_ws(tmp);
    size_t len = strlen(s);
    if (len >= 2 && ((s[0] == '"' && s[len - 1] == '"') || (s[0] == '\'' && s[len - 1] == '\''))) {
        s[len - 1] = '\0';
        s++;
    }
    strncpy(dst, s, cap - 1);
    dst[cap - 1] = '\0';
}

static void apply_kv_option(OpmHandler *h, const char *key, const char *val) {
    if (!key || !val || !key[0]) return;
    char tok[TOG_PATH_MAX];
    first_tok(val, tok, sizeof(tok));
    if (!tok[0]) return;

    int arr[8];

    if (streq_ci(key, "InputFile") || strcmp(key, "i") == 0) {
        copy_path_val(val, h->input_file, sizeof(h->input_file));
    } else if (streq_ci(key, "OutKeyName") || streq_ci(key, "okn")) {
        copy_path_val(val, h->out_keyname, sizeof(h->out_keyname));
    } else if (streq_ci(key, "TogConfigFile")) {
        copy_path_val(val, h->tog_cfg_file, sizeof(h->tog_cfg_file));
    } else if (streq_ci(key, "TogDiagLog")) {
        copy_path_val(val, h->diag_log_path, sizeof(h->diag_log_path));
    } else if (streq_ci(key, "IsTrackOut") || strcmp(key, "o") == 0) {
        h->is_track_out = (atoi(tok) != 0);
    } else if (streq_ci(key, "FramesToBeEncoded") || strcmp(key, "f") == 0) {
        h->frames_to_encode = atoi(tok);
    } else if (streq_ci(key, "FrameNumbers")) {
        h->frame_num = atoi(tok);
    } else if (streq_ci(key, "FrameSkip") || streq_ci(key, "fs")) {
        h->frame_skip = atoi(tok);
    } else if (streq_ci(key, "FrameIdStart")) {
        h->frame_id_start = atoi(tok);
    } else if (streq_ci(key, "PlotMode")) {
        h->plot_mode = (OpmPlotMode)atoi(tok);
    } else if (streq_ci(key, "Verbosity") || strcmp(key, "v") == 0) {
        h->verbosity = (OpmMsgLevel)atoi(tok);
    } else if (streq_ci(key, "OrgRawWidth")) {
        h->org_width = atoi(tok);
    } else if (streq_ci(key, "OrgRawHeight")) {
        h->org_height = atoi(tok);
    } else if (streq_ci(key, "BitDepth")) {
        h->bit_depth = atoi(tok);
    } else if (streq_ci(key, "RawShrinkBit")) {
        h->raw_shrink_bit = atoi(tok);
    } else if (streq_ci(key, "ValidX")) {
        h->valid_x0 = atoi(tok);
    } else if (streq_ci(key, "ValidY")) {
        h->valid_y0 = atoi(tok);
    } else if (streq_ci(key, "ValidWidth")) {
        h->valid_w = atoi(tok);
    } else if (streq_ci(key, "ValidHeight")) {
        h->valid_h = atoi(tok);
    } else if (streq_ci(key, "ValidRegion") || strcmp(key, "r") == 0) {
        if (parse_int_list(val, arr, 4) == 4) {
            h->valid_x0 = arr[0]; h->valid_y0 = arr[1];
            h->valid_w  = arr[2]; h->valid_h  = arr[3];
        }
    } else if (streq_ci(key, "CountPerInch") || streq_ci(key, "cpi")) {
        int n = parse_int_list(val, arr, 2);
        if (n >= 1) {
            h->cpi_x = arr[0];
            h->cpi_y = (n >= 2) ? arr[1] : arr[0];
        }
    } else if (streq_ci(key, "MinSubPelBit")) {
        h->min_subpel_bit = atoi(tok);
    } else if (streq_ci(key, "LatchPeriod")) {
        h->latch_period = atoi(tok);
    }
    /* AE parameters */
    else if (streq_ci(key, "AeEnable")) {
        h->ae_cfg.enable = atoi(tok);
    } else if (streq_ci(key, "AeWindow")) {
        if (parse_int_list(val, arr, 4) == 4) {
            h->ae_cfg.win_x0 = arr[0]; h->ae_cfg.win_y0 = arr[1];
            h->ae_cfg.win_w  = arr[2]; h->ae_cfg.win_h  = arr[3];
        }
    } else if (streq_ci(key, "AeYTarget")) {
        h->ae_cfg.y_target = atoi(tok);
    } else if (streq_ci(key, "AeYMarginIn")) {
        h->ae_cfg.y_margin_in = atoi(tok);
    } else if (streq_ci(key, "AeYMarginOut")) {
        h->ae_cfg.y_margin_out = atoi(tok);
    } else if (streq_ci(key, "AeStageInit")) {
        h->ae_cfg.ae_stage_init = atoi(tok);
    } else if (streq_ci(key, "AeStageMin")) {
        h->ae_cfg.ae_stage_min = atoi(tok);
    } else if (streq_ci(key, "AeStageMax")) {
        h->ae_cfg.ae_stage_max = atoi(tok);
    } else if (streq_ci(key, "AgStageInit")) {
        h->ae_cfg.ag_stage_init = atoi(tok);
    } else if (streq_ci(key, "AgStageMin")) {
        h->ae_cfg.ag_stage_min = atoi(tok);
    } else if (streq_ci(key, "AgStageMax")) {
        h->ae_cfg.ag_stage_max = atoi(tok);
    } else if (streq_ci(key, "AeChkPeriod")) {
        h->ae_cfg.check_period = atoi(tok);
    }
    /* Lift parameters */
    else if (streq_ci(key, "LiftMode")) {
        h->lift_cfg.lift_mode = atoi(tok);
    } else if (streq_ci(key, "SuperLowEnable")) {
        h->lift_cfg.super_low_enable = atoi(tok);
    } else if (streq_ci(key, "LodThdIQ")) {
        int n = parse_int_list(val, arr, 6);
        for (int k = 0; k < n && k < 6; ++k) h->lift_cfg.lod_thd_iq[k] = arr[k];
    } else if (streq_ci(key, "AeZoneNear")) {
        if (parse_int_list(val, arr, 4) == 4) {
            h->lift_cfg.near_x0 = arr[0]; h->lift_cfg.near_y0 = arr[1];
            h->lift_cfg.near_w  = arr[2]; h->lift_cfg.near_h  = arr[3];
        }
    } else if (streq_ci(key, "AeZoneFar")) {
        if (parse_int_list(val, arr, 4) == 4) {
            h->lift_cfg.far_x0 = arr[0]; h->lift_cfg.far_y0 = arr[1];
            h->lift_cfg.far_w  = arr[2]; h->lift_cfg.far_h  = arr[3];
        }
    } else if (streq_ci(key, "LodThdYMean")) {
        if (parse_int_list(val, arr, 2) == 2) {
            h->lift_cfg.lod_thd_y_mean_in  = arr[0];
            h->lift_cfg.lod_thd_y_mean_out = arr[1];
        }
    } else if (streq_ci(key, "LodDiffYMaxMean")) {
        if (parse_int_list(val, arr, 2) == 2) {
            h->lift_cfg.lod_diff_max_in  = arr[0];
            h->lift_cfg.lod_diff_max_out = arr[1];
        }
    } else if (streq_ci(key, "LodDiffZone")) {
        if (parse_int_list(val, arr, 2) == 2) {
            h->lift_cfg.lod_diff_zone_in  = arr[0];
            h->lift_cfg.lod_diff_zone_out = arr[1];
        }
    } else if (streq_ci(key, "LodLockInCount")) {
        h->lift_cfg.lock_in_count = atoi(tok);
    } else if (streq_ci(key, "LodEscapeCount")) {
        h->lift_cfg.escape_count = atoi(tok);
    }
    /* Power / Sleep parameters */
    else if (streq_ci(key, "SleepEnable")) {
        h->power_cfg.enable = atoi(tok);
    } else if (streq_ci(key, "DeepSleepClearBs")) {
        h->power_cfg.deep_sleep_clear_bs = atoi(tok);
    } else if (streq_ci(key, "RunToSleepPeriod")) {
        h->run_to_slp_prd = atoi(tok);
    } else if (streq_ci(key, "RunToSleepPeriodUnit")) {
        h->run_to_slp_unit = atoi(tok);
    } else if (streq_ci(key, "SleepDownShiftTime")) {
        int n = parse_int_list(val, arr, 3);
        for (int k = 0; k < n && k < 3; ++k) h->sleep_dn_time[k] = arr[k];
    } else if (streq_ci(key, "SleepDownShiftTimeUnit")) {
        int n = parse_int_list(val, arr, 3);
        for (int k = 0; k < n && k < 3; ++k) h->sleep_dn_unit[k] = arr[k];
    } else if (streq_ci(key, "Sleep1Ms")) {
        h->power_cfg.run_to_sleep1_ms = atoi(tok);
    } else if (streq_ci(key, "Sleep2Ms")) {
        h->power_cfg.sleep1_to_sleep2_ms = atoi(tok);
    } else if (streq_ci(key, "Sleep3Ms")) {
        h->power_cfg.sleep2_to_sleep3_ms = atoi(tok);
    } else if (streq_ci(key, "DynamicFpsEnable")) {
        h->power_cfg.dynamic_fps_enable = atoi(tok);
    } else if (streq_ci(key, "HoldOnMs")) {
        h->power_cfg.hold_on_ms = atoi(tok);
    } else if (streq_ci(key, "SleepWakeSadQ4")) {
        h->power_cfg.sleep_wake_sad_q4 = atoi(tok);
    } else if (streq_ci(key, "SleepWakeDecorrQ8")) {
        h->power_cfg.sleep_wake_decorr_q8 = atoi(tok);
    } else if (streq_ci(key, "RunVelThdQ8")) {
        int n = parse_int_list(val, arr, 3);
        if (n >= 1 && arr[0] > 0) h->power_cfg.run_vel_thd0_q8 = arr[0];
        if (n >= 2 && arr[1] > 0) h->power_cfg.run_vel_thd1_q8 = arr[1];
        if (n >= 3 && arr[2] > 0) h->power_cfg.run_vel_thd2_q8 = arr[2];
    }
}

static bool load_host_cfg_file(OpmHandler *h, const char *path) {
    FILE *fp = fopen(path, "r");
    if (!fp) return false;
    strncpy(h->cfg_file_path, path, sizeof(h->cfg_file_path) - 1);

    char line[512];
    while (fgets(line, (int)sizeof(line), fp)) {
        char *hash = strchr(line, '#');
        if (hash) *hash = '\0';
        char *tr = trim_ws(line);
        if (!tr[0]) continue;
        char *col = strchr(tr, ':');
        if (!col) continue;
        *col = '\0';
        char *k = trim_ws(tr);
        char *v = trim_ws(col + 1);
        if (k[0] && v[0]) apply_kv_option(h, k, v);
    }
    fclose(fp);
    return true;
}

/* ============================================================================
 * 31 Primary SDK Exports
 * ============================================================================ */

TOG_OPM_API OpmHandler *optmouse_create(void) {
    OpmHandler *h = (OpmHandler *)calloc(1, sizeof(OpmHandler));
    if (!h) return NULL;
    h->verbosity      = OPM_INFO;
    h->is_track_out   = true;
    h->frame_id_start = -1;
    h->bit_depth      = 8;
    h->min_subpel_bit = 4;
    h->latch_period   = 1000;
    tog_ae_config_defaults(&h->ae_cfg);
    tog_lift_config_defaults(&h->lift_cfg);
    tog_power_config_defaults(&h->power_cfg);
    return h;
}

TOG_OPM_API ErrorCodes optmouse_parse_config(
    OpmHandler *h, int argc, char *argv[], void *msgCtx, OpmLoggingCallback msgFnc)
{
    if (!h) return OPM_ERR_INITIALIZE;
    h->msg_ctx = msgCtx;
    h->msg_fnc = msgFnc;

    if (argc > 0) {
        argc--;
        argv++;
    }

    /* Two-pass: load -c config files first so CLI flags can override them */
    for (int i = 0; i < argc; ++i) {
        if (!argv[i]) continue;
        if (strcmp(argv[i], "-c") == 0 && i + 1 < argc && argv[i + 1]) {
            load_host_cfg_file(h, argv[i + 1]);
            i++;
        } else if (strncmp(argv[i], "--c=", 4) == 0) {
            load_host_cfg_file(h, argv[i] + 4);
        }
    }

    for (int i = 0; i < argc; ++i) {
        const char *arg = argv[i];
        if (!arg) continue;
        if (strcmp(arg, "-c") == 0 && i + 1 < argc) { i++; continue; }
        if (strncmp(arg, "--c=", 4) == 0) continue;

        if (strcmp(arg, "--help") == 0 || strcmp(arg, "-h") == 0) {
            h->show_help = true;
            return OPM_PARAM_INFO;
        }
        if (strcmp(arg, "--version") == 0) {
            h->show_version = true;
            return OPM_PARAM_INFO;
        }

        if (arg[0] == '-') {
            const char *key = arg + 1;
            if (*key == '-') key++;
            const char *eq = strchr(key, '=');
            if (eq) {
                char kbuf[128];
                size_t klen = (size_t)(eq - key);
                if (klen >= sizeof(kbuf)) klen = sizeof(kbuf) - 1;
                memcpy(kbuf, key, klen);
                kbuf[klen] = '\0';
                apply_kv_option(h, kbuf, eq + 1);
            } else if (i + 1 < argc && argv[i + 1]) {
                apply_kv_option(h, key, argv[i + 1]);
                i++;
            }
        }
    }

    return OPM_OK;
}

TOG_OPM_API ErrorCodes optmouse_open(OpmHandler *h, int frameRate) {
    if (!h) return OPM_ERR_INITIALIZE;
    if (h->initialized) return OPM_ERR_INITIALIZE;

    h->frame_rate = (frameRate > 0) ? frameRate : 2000;

    /* Resolve TogConfigFile (if specified) or fall back to main cfg file (supports single-file cfg!) */
    char resolved_tog_cfg[TOG_PATH_MAX] = { 0 };
    if (h->tog_cfg_file[0]) {
        resolve_relative_to_cfg(h->cfg_file_path, h->tog_cfg_file, resolved_tog_cfg, sizeof(resolved_tog_cfg));
    } else if (h->cfg_file_path[0]) {
        strncpy(resolved_tog_cfg, h->cfg_file_path, sizeof(resolved_tog_cfg) - 1);
    }

    tog_ae_init(&h->ae, &h->ae_cfg, h->wr_expo, h->wr_gain, h->rd_expo, h->rd_gain);
    tog_lift_init(&h->lift, &h->lift_cfg);
    if (h->run_to_slp_prd > 0 && h->run_to_slp_unit > 0) {
        h->power_cfg.run_to_sleep1_ms = h->run_to_slp_prd * h->run_to_slp_unit;
    }
    if (h->sleep_dn_time[0] > 0 && h->sleep_dn_unit[0] > 0) {
        h->power_cfg.sleep1_to_sleep2_ms = h->sleep_dn_time[0] * h->sleep_dn_unit[0];
    }
    if (h->sleep_dn_time[1] > 0 && h->sleep_dn_unit[1] > 0) {
        h->power_cfg.sleep2_to_sleep3_ms = h->sleep_dn_time[1] * h->sleep_dn_unit[1];
    }
    tog_power_init(&h->power, &h->power_cfg, h->frame_rate);

    if (!tog_bridge_init(
            &h->bridge,
            resolved_tog_cfg[0] ? resolved_tog_cfg : NULL,
            h->valid_x0, h->valid_y0, h->valid_w, h->valid_h,
            h->raw_shrink_bit,
            h->cpi_x, h->cpi_y,
            h->min_subpel_bit)) {
        strncpy(h->last_error, "tog_bridge_init failed", sizeof(h->last_error) - 1);
        return OPM_ERR_INITIALIZE;
    }

    if (h->diag_log_path[0]) {
        h->diag_fp = fopen(h->diag_log_path, "w");
        if (h->diag_fp) {
            fprintf(h->diag_fp,
                "[TOG_STANDALONE_OPEN] fps=%d org=%dx%d bd=%d roi=(%d,%d,%d,%d) cpi=(%d,%d) ae_en=%d ae_cb=%d lift=%d cfg=%s\n",
                h->frame_rate, h->org_width, h->org_height, h->bit_depth,
                h->valid_x0, h->valid_y0, h->valid_w, h->valid_h,
                h->cpi_x, h->cpi_y, h->ae_cfg.enable, (h->wr_expo != NULL) ? 1 : 0,
                h->lift_cfg.lift_mode, resolved_tog_cfg);
            fflush(h->diag_fp);
        }
    }

    h->n_frames    = h->frame_skip;
    h->initialized = true;
    opm_log(h, OPM_INFO, "ToG Standalone libnavi.dll initialized (fps=%d, cpi=%d/%d, cfg=%s)\n",
            h->frame_rate, h->cpi_x, h->cpi_y, resolved_tog_cfg[0] ? resolved_tog_cfg : "<defaults>");
    return OPM_OK;
}

TOG_OPM_API ErrorCodes optmouse_close(OpmHandler *h) {
    if (!h) return OPM_ERR_INITIALIZE;
    if (h->diag_fp) {
        fprintf(h->diag_fp, "[TOG_STANDALONE_CLOSE] frames=%d bad_f=%u ovf=%u csbc_upd=%d\n",
                h->n_frames, h->bad_frames, h->last_out.overflow_count, h->last_out.csbc_updates);
        fclose(h->diag_fp);
        h->diag_fp = NULL;
    }
    h->initialized = false;
    free(h);
    return OPM_OK;
}

TOG_OPM_API ErrorCodes optmouse_perform(OpmHandler *h, Plane *curBuf, OpmDelta *delta) {
    if (!h || !h->initialized || !curBuf || !curBuf->ptr || !delta) {
        return OPM_ERR_INITIALIZE;
    }

    const int32_t fw = curBuf->width;
    const int32_t fh = curBuf->height;
    const int32_t st = (curBuf->stride >= fw) ? curBuf->stride : fw;
    const int32_t bd = (curBuf->bd > 0) ? curBuf->bd : h->bit_depth;

    /* Resolve ROI for AE/Lift inspection matching tog_bridge_step */
    int32_t rx0 = h->bridge.valid_x0;
    int32_t ry0 = h->bridge.valid_y0;
    int32_t rw  = h->bridge.valid_w;
    int32_t rh  = h->bridge.valid_h;
    if (rw <= 0 || rh <= 0) {
        if (fw == 64 && fh == 64) { rx0 = 12; ry0 = 12; rw = 40; rh = 40; }
        else                      { rx0 = 0;  ry0 = 0;  rw = fw; rh = fh; }
    }
    if (rx0 + rw > fw) rw = fw - rx0;
    if (ry0 + rh > fh) rh = fh - ry0;

    const int16_t *roi_ptr = curBuf->ptr + ry0 * st + rx0;

    /* 0. Hardware corrupt-frame guard (reject out-of-range pixels e.g. 20MHz FX3/FPGA glitches) */
    {
        int32_t eff_bd = (bd > 0 && bd <= 14) ? bd : 10;
        int32_t pix_max = (1 << eff_bd) - 1;
        bool is_bad = false;
        for (int32_t y = 0; y < rh && !is_bad; ++y) {
            const int16_t *r = roi_ptr + y * st;
            for (int32_t x = 0; x < rw; ++x) {
                int32_t v = r[x];
                if (v < 0 || v > pix_max) {
                    is_bad = true;
                    break;
                }
            }
        }
        if (is_bad) {
            h->bad_frames++;
            h->bad_recover_cnt = 30; /* wait 30 clean frames (~7.5ms@4kHz) so burst startup glitches settle before anchoring */
            tog_tracker_on_lift_land(&h->bridge.tracker);
            h->last_out.delta_x = 0;
            h->last_out.delta_y = 0;
            delta->x = 0;
            delta->y = 0;
            h->n_frames++;
            return OPM_OK;
        }
        if (h->bad_recover_cnt > 0) {
            h->bad_recover_cnt--;
            tog_tracker_on_lift_land(&h->bridge.tracker);
            h->last_out.delta_x = 0;
            h->last_out.delta_y = 0;
            delta->x = 0;
            delta->y = 0;
            h->n_frames++;
            return OPM_OK;
        }
    }

    /* 1. Hardware AE/AG & 8-bit luminance stats */
    tog_ae_step(&h->ae, roi_ptr, rw, rh, st, bd - h->bridge.raw_shrink_bit, curBuf->aeIdx);

    /* 2. 3-tier LoD Lift-off / super-low airborne protection */
    int32_t prev_iq = (h->n_frames > 0) ? h->last_out.squal_int : (h->ae.last_y_max8 - h->ae.last_y_min8);
    bool is_lifted = tog_lift_step(
        &h->lift, roi_ptr, rw, rh, st, bd - h->bridge.raw_shrink_bit,
        h->ae.last_y_mean8, h->ae.last_y_max8, prev_iq);
    h->last_lifted = is_lifted;
    if (is_lifted) h->latch_lift_cnt = (h->latch_period > 0) ? h->latch_period : 1;
    else if (h->latch_lift_cnt > 0) h->latch_lift_cnt--;

    /* 3 & 4. Dynamic Rate Control (Run0..3 + HoldOn + Sleep1..3 1-pt wake) & Tracker */
    if (h->power_cfg.enable && h->power_cfg.dynamic_fps_enable && !is_lifted) {
        TogPowerState prev_state = h->power.state;
        if (!tog_power_should_sample(&h->power)) {
            tog_power_tick_idle(&h->power);
            h->last_out.delta_x = 0;
            h->last_out.delta_y = 0;
            delta->x = 0;
            delta->y = 0;
            h->n_frames++;
            return OPM_OK;
        }
        if (prev_state >= TOG_PWR_SLEEP1) {
            const int16_t *s_roi = NULL;
            int32_t s_rw = 0, s_rh = 0, s_st = 0;
            int32_t cur_var_q8 = 0, cov00_q8 = 0, bs00_q8 = 0, th_coast_q8 = 16;
            tog_bridge_eval_sleep_1pt(
                &h->bridge, curBuf->ptr, fw, fh, st, false,
                &s_roi, &s_rw, &s_rh, &s_st,
                &cur_var_q8, &cov00_q8, &bs00_q8, &th_coast_q8);
            if (tog_power_check_sleep_wake(
                    &h->power, s_roi, s_rw, s_rh, s_st,
                    cur_var_q8, cov00_q8, bs00_q8, th_coast_q8)) {
                tog_power_force_wake(&h->power);
                tog_bridge_on_sleep_wake(
                    &h->bridge,
                    h->power.just_woke_deep && (h->power_cfg.deep_sleep_clear_bs != 0));
                tog_bridge_step(&h->bridge, curBuf->ptr, fw, fh, st, is_lifted, &h->last_out);
            } else {
                tog_power_tick_sleep_stay(&h->power);
                h->last_out.delta_x = 0;
                h->last_out.delta_y = 0;
                delta->x = 0;
                delta->y = 0;
                h->n_frames++;
                return OPM_OK;
            }
        } else {
            tog_bridge_step(&h->bridge, curBuf->ptr, fw, fh, st, is_lifted, &h->last_out);
            /* Never downshift or sleep while online CSBC has not built its first valid B_S table */
            bool bs_calibrating = h->bridge.tracker.has_bs_table &&
                                  !h->bridge.tracker.bs_valid &&
                                  (h->bridge.tracker.csbc_updates == 0);
            if (bs_calibrating) {
                h->power.sampled_frames++;
                h->power.state        = TOG_PWR_RUN;
                h->power.run_node     = TOG_RUN_0;
                h->power.still_frames = 0;
                h->power.hold_on_cnt  = 0;
            } else {
                tog_power_step(&h->power, h->last_out.raw_dx_q8, h->last_out.raw_dy_q8,
                               h->last_out.delta_x, h->last_out.delta_y, is_lifted);
            }
            if (h->power.state == TOG_PWR_SLEEP1 && prev_state == TOG_PWR_RUN) {
                const int16_t *s_roi = NULL;
                int32_t s_rw = 0, s_rh = 0, s_st = 0;
                int32_t cur_var_q8 = 0, cov00_q8 = 0, bs00_q8 = 0, th_coast_q8 = 16;
                if (tog_bridge_eval_sleep_1pt(
                        &h->bridge, curBuf->ptr, fw, fh, st, true,
                        &s_roi, &s_rw, &s_rh, &s_st,
                        &cur_var_q8, &cov00_q8, &bs00_q8, &th_coast_q8)) {
                    tog_power_capture_sleep_ref(&h->power, s_roi, s_rw, s_rh, s_st, cur_var_q8);
                }
            }
        }
    } else {
        tog_bridge_step(&h->bridge, curBuf->ptr, fw, fh, st, is_lifted, &h->last_out);
        tog_power_step(&h->power, h->last_out.raw_dx_q8, h->last_out.raw_dy_q8,
                       h->last_out.delta_x, h->last_out.delta_y, is_lifted);
        if (h->power.just_woke_deep) {
            tog_bridge_on_sleep_wake(&h->bridge, h->power_cfg.deep_sleep_clear_bs != 0);
        } else if (h->power.just_woke_light) {
            tog_bridge_on_sleep_wake(&h->bridge, false);
        }
    }

    delta->x = h->last_out.delta_x;
    delta->y = h->last_out.delta_y;

    if (h->diag_fp && (h->n_frames == 0 || (h->n_frames % 2000) == 0)) {
        fprintf(h->diag_fp,
            "[f=%d] in=%dx%d(st=%d,bd=%d) d=(%d,%d) y8=%d expo=%d lift=%d surf=%d csbc=%d(upd=%d) ae_sc=%d ovf=%u\n",
            h->n_frames, fw, fh, st, bd, delta->x, delta->y,
            h->ae.last_y_mean8, h->ae.expo_idx, is_lifted ? 1 : 0,
            (int)h->last_out.active_surface, (int)h->last_out.csbc_state,
            h->last_out.csbc_updates, h->last_out.ae_scale_q8, h->last_out.overflow_count);
        fflush(h->diag_fp);
    }

    h->n_frames++;
    return OPM_OK;
}

TOG_OPM_API ErrorCodes optmouse_get_appconfig(OpmHandler *h, OpmAppParam *app) {
    if (!h || !app) return OPM_ERR_INITIALIZE;
    app->m_inputFileName     = h->input_file;
    app->m_outKeyName        = h->out_keyname;
    app->m_isTrackOut        = h->is_track_out;
    app->m_frameNum          = h->frame_num;
    app->m_frameSkip         = h->frame_skip;
    app->m_frameIdStart      = h->frame_id_start;
    app->m_framesToBeEncoded = h->frames_to_encode;
    app->m_showVersion       = h->show_version;
    app->m_showHelp          = h->show_help;
    app->m_plotMode          = h->plot_mode;
    return OPM_OK;
}

TOG_OPM_API ErrorCodes optmouse_set_aeag_callback(
    OpmHandler *h,
    OpmWriteExpoCallback wrExpo, OpmWriteGainCallback wrGain,
    OpmReadExpoCallback rdExpo, OpmReadGainCallback rdGain)
{
    if (!h) return OPM_ERR_INITIALIZE;
    h->wr_expo = wrExpo;
    h->wr_gain = wrGain;
    h->rd_expo = rdExpo;
    h->rd_gain = rdGain;
    h->ae.wr_expo = wrExpo;
    h->ae.wr_gain = wrGain;
    h->ae.rd_expo = rdExpo;
    h->ae.rd_gain = rdGain;
    return OPM_OK;
}

TOG_OPM_API const char *opm_get_version(OpmHandler *h) {
    (void)h;
    return "ToG_Standalone-1.0.0 (Pure C99, 0-OpenCV)";
}

TOG_OPM_API const char *opm_get_last_error(OpmHandler *h) {
    if (!h) return "";
    return h->last_error;
}

TOG_OPM_API const char *opm_get_optmouse_information(void) {
    return "ToG_Tracker Standalone libnavi.dll (Pure C99 Bit-True, Zero OpenCV Dependency)\n";
}

TOG_OPM_API bool opm_get_debug_points(OpmHandler *h, void **prd_pts, void **det_pts, void **upd_fns) {
    (void)h;
    if (prd_pts) *prd_pts = NULL;
    if (det_pts) *det_pts = NULL;
    if (upd_fns) *upd_fns = NULL;
    return false;
}

TOG_OPM_API bool opm_get_stats(OpmHandler *h, OpmIntStat *intStat, OpmUsrStat *usrStat) {
    if (!h) return false;
    if (intStat) {
        memset(intStat, 0, sizeof(*intStat));
        intStat->nFrames        = h->n_frames;
        intStat->curVel.x       = h->last_out.raw_dx_q8 >> 4;
        intStat->curVel.y       = h->last_out.raw_dy_q8 >> 4;
        intStat->unitCurVel.x   = intStat->curVel.x;
        intStat->unitCurVel.y   = intStat->curVel.y;
        intStat->sumAbsFeat     = h->last_out.squal_int;
        intStat->maxCrossCor    = h->last_out.best_score;
        intStat->updateFrame    = h->last_out.kf_updated ? 1 : 0;
        intStat->powerState     = (int)h->power.state;
        intStat->liftState      = h->last_lifted ? 1 : 0;
        intStat->yMean8         = h->ae.last_y_mean8;
        intStat->yNearMean8     = h->lift.y_near_mean8;
        intStat->yFarMean8      = h->lift.y_far_mean8;
        intStat->yDiffMaxMean8  = h->ae.last_y_max8 - h->ae.last_y_mean8;
        intStat->latchLift      = (h->latch_lift_cnt > 0) ? 1 : 0;
        intStat->dbgMsg[0]      = (int)h->last_out.active_surface;
        intStat->dbgMsg[1]      = (int)h->last_out.csbc_state;
        intStat->dbgMsg[2]      = h->last_out.csbc_updates;
        intStat->dbgMsg[3]      = h->last_out.is_coasting ? 1 : 0;
        intStat->dbgMsg[4]      = h->last_out.ae_scale_q8;
        intStat->dbgMsg[5]      = (int)h->last_out.overflow_count;
        intStat->dbgMsg[6]      = (int)h->bridge.tracker.landing.state;
        intStat->dbgMsg[7]      = (int)h->bridge.tracker.landing.total_locks;
        intStat->dbgMsg[8]      = h->bridge.tracker.landing.last_lock_frames;
        intStat->dbgMsg[9]      = h->bridge.tracker.landing.last_lock_vx;
        intStat->dbgMsg[10]     = h->bridge.tracker.landing.last_lock_vy;
        intStat->dbgMsg[11]     = (int)h->bridge.tracker.loss_reacq_count;
        intStat->dbgMsg[12]     = (int)h->power.run_node;
        intStat->dbgMsg[13]     = tog_power_get_clock_div(&h->power);
        intStat->dbgMsg[14]     = (int)h->power.sampled_frames;
        intStat->dbgMsg[15]     = (int)h->power.skipped_frames;
        intStat->dbgMsg[16]     = (int)h->power.wake_by_sad_cnt;
        intStat->dbgMsg[17]     = (int)h->power.wake_by_decorr_cnt;
        intStat->dbgMsg[18]     = (int)h->power.wake_by_dust_cnt;
    }
    if (usrStat) {
        memset(usrStat, 0, sizeof(*usrStat));
        usrStat->op_state      = (uint8_t)h->power.state;
        usrStat->is_lifted     = h->last_lifted ? 1 : 0;
        usrStat->is_lowtexture = h->last_out.is_coasting ? 1 : 0;
        int spd = (abs(h->last_out.raw_dx_q8) + abs(h->last_out.raw_dy_q8)) >> 3;
        usrStat->idx_speed     = (uint8_t)(spd > 255 ? 255 : spd);
        int ac = (h->last_out.best_score > 0) ? (h->last_out.best_score >> 7) : 0;
        usrStat->idx_iq_autoCor = (uint8_t)(ac > 255 ? 255 : ac);
        usrStat->idx_shutter   = (uint8_t)((h->ae.expo_idx < 0) ? 0 : (h->ae.expo_idx > 255 ? 255 : h->ae.expo_idx));
        usrStat->mean8         = (uint8_t)((h->ae.last_y_mean8 < 0) ? 0 : (h->ae.last_y_mean8 > 255 ? 255 : h->ae.last_y_mean8));
        usrStat->delta_x       = (int16_t)h->last_out.delta_x;
        usrStat->delta_y       = (int16_t)h->last_out.delta_y;
        int sq = h->last_out.squal_int;
        usrStat->idx_iq_sumAbsFeat0 = (uint8_t)((sq < 0) ? 0 : (sq > 255 ? 255 : sq));
        usrStat->idx_iq_sumAbsFeat1 = usrStat->idx_iq_sumAbsFeat0;
    }
    return true;
}

TOG_OPM_API bool opm_set_cpi(OpmHandler *h, const int cpix, const int cpiy) {
    if (!h) return false;
    h->cpi_x = cpix;
    h->cpi_y = (cpiy > 0) ? cpiy : cpix;
    if (h->initialized) tog_bridge_set_cpi(&h->bridge, h->cpi_x, h->cpi_y);
    return true;
}

TOG_OPM_API bool opm_set_surface_filter_mode(OpmHandler *h, const char *filterList, const char *customFilterName) {
    (void)customFilterName;
    if (!h || !filterList) return false;
    if (!h->initialized) return true;
    /* Map common host filter names cleanly to ToG_Tracker filter types */
    if (strstr(filterList, "3x7_r0") || strstr(filterList, "bp3x7_r0")) {
        tog_bridge_set_filter(&h->bridge, TOG_FILTER_BANDPASS3X7_R0);
    } else if (strstr(filterList, "3x7") || strstr(filterList, "bandpass")) {
        tog_bridge_set_filter(&h->bridge, TOG_FILTER_BANDPASS3X7);
    } else if (strstr(filterList, "lap4")) {
        tog_bridge_set_filter(&h->bridge, TOG_FILTER_BOX2_LAP4);
    } else if (strstr(filterList, "lap8")) {
        tog_bridge_set_filter(&h->bridge, TOG_FILTER_BOX2_LAP8);
    } else if (strstr(filterList, "wide_dog")) {
        tog_bridge_set_filter(&h->bridge, TOG_FILTER_WIDE_DOG5X5);
    } else if (strstr(filterList, "dog")) {
        tog_bridge_set_filter(&h->bridge, TOG_FILTER_DOG5X5_ZN);
    } else if (strstr(filterList, "box2") && strstr(filterList, "corner")) {
        tog_bridge_set_filter(&h->bridge, TOG_FILTER_OPTNAVI_CTRL);
    } else if (strstr(filterList, "box2") || strstr(filterList, "saddle3")) {
        tog_bridge_set_filter(&h->bridge, TOG_FILTER_BOX2_SADDLE3);
    } else if (strstr(filterList, "corner")) {
        tog_bridge_set_filter(&h->bridge, TOG_FILTER_CORNER3X3);
    }
    return true;
}

TOG_OPM_API bool opm_set_align_shift_mode(OpmHandler *h, const int mode) {
    (void)mode;
    return (h != NULL);
}

TOG_OPM_API bool opm_set_interpolation_mode(OpmHandler *h, const int mode) {
    if (!h) return false;
    if (!h->initialized) return true;
    /* Map UI mode selector 0..4 to ToG subpixel solvers */
    switch (mode) {
    case 0:  tog_bridge_set_subpixel(&h->bridge, TOG_SUBPEL_OPTNAVI_3X3); break;
    case 1:  tog_bridge_set_subpixel(&h->bridge, TOG_SUBPEL_PARABOLIC_1D_PROJ); break;
    case 2:  tog_bridge_set_subpixel(&h->bridge, TOG_SUBPEL_PARABOLIC_2D_APPROX); break;
    case 3:  tog_bridge_set_subpixel(&h->bridge, TOG_SUBPEL_PARABOLIC_2D_DECOMP); break;
    default: tog_bridge_set_subpixel(&h->bridge, TOG_SUBPEL_PARABOLIC_2D); break;
    }
    return true;
}

TOG_OPM_API bool opm_set_raw_image_size(OpmHandler *h, const int width, const int height, const int bitdepth) {
    if (!h) return false;
    h->org_width  = width;
    h->org_height = height;
    h->bit_depth  = bitdepth;
    return true;
}

TOG_OPM_API bool opm_get_raw_image_size(OpmHandler *h, int *width, int *height, int *bitdepth) {
    if (!h) return false;
    if (width)    *width    = h->org_width;
    if (height)   *height   = h->org_height;
    if (bitdepth) *bitdepth = h->bit_depth;
    return true;
}

TOG_OPM_API bool opm_set_ae_software_simulation(
    OpmHandler *h, int yTarget, int yMrgIn, int minIdx, int maxIdx,
    int x0, int y0, int width, int height)
{
    if (!h) return false;
    return tog_ae_set_sw_sim(&h->ae, yTarget, yMrgIn, minIdx, maxIdx, x0, y0, width, height);
}

TOG_OPM_API bool opm_get_ae_configuration(
    OpmHandler *h, int *yTarget, int *yMrgIn, int *minIdx, int *maxIdx,
    int *x0, int *y0, int *width, int *height)
{
    if (!h) return false;
    if (yTarget) *yTarget = h->ae_cfg.y_target;
    if (yMrgIn)  *yMrgIn  = h->ae_cfg.y_margin_in;
    if (minIdx)  *minIdx  = h->ae_cfg.ae_stage_min;
    if (maxIdx)  *maxIdx  = h->ae_cfg.ae_stage_max;
    if (x0)      *x0      = h->ae_cfg.win_x0;
    if (y0)      *y0      = h->ae_cfg.win_y0;
    if (width)   *width   = h->ae_cfg.win_w;
    if (height)  *height  = h->ae_cfg.win_h;
    return true;
}

TOG_OPM_API bool opm_get_ae_index(OpmHandler *h, int *index) {
    if (!h || !index) return false;
    *index = h->ae.expo_idx;
    return true;
}

TOG_OPM_API bool opm_turnoff_ae_software_simulation(OpmHandler *h) {
    if (!h) return false;
    tog_ae_disable_sw_sim(&h->ae);
    return true;
}

TOG_OPM_API int opm_print_summary(OpmHandler *h) {
    if (!h || !h->initialized) return OPM_ERR_INITIALIZE;
    return OPM_OK;
}

TOG_OPM_API bool opm_get_verbosity(OpmHandler *h, OpmMsgLevel *verbosity) {
    if (!h || !verbosity) return false;
    *verbosity = h->verbosity;
    return true;
}

TOG_OPM_API bool opm_set_output_keyname(OpmHandler *h, const char *name) {
    if (!h || !name) return false;
    strncpy(h->out_keyname, name, sizeof(h->out_keyname) - 1);
    return true;
}

TOG_OPM_API const char *opm_get_error_msg(int nRet) {
    switch (nRet) {
    case OPM_OK:                   return "expected behavior";
    case OPM_ERR_INITIALIZE:       return "not initialized or invalid state";
    case OPM_ERR_ALLOCATE:         return "internal allocation error";
    case OPM_ERR_PARAMETER:        return "invalid parameter";
    case OPM_ERR_NOT_SUPPORTED:    return "unsupported request";
    default:                       return "unspecified error";
    }
}

TOG_OPM_API const char *opm_get_compile_info_string(void) {
    return "[Windows][MSVC C99][64 bit][ToG Standalone Zero-OpenCV]";
}

TOG_OPM_API const char *opm_get_app_config_as_string(OpmHandler *h, OpmMsgLevel lvl) {
    (void)lvl;
    if (!h) return "";
    snprintf(h->info_buf, sizeof(h->info_buf),
             "ToG Standalone [info]: Input=%s, Format=%dx%d (%d-bit), ROI=(%d,%d,%d,%d), CPI=(%d,%d)\n",
             h->input_file, h->org_width, h->org_height, h->bit_depth,
             h->valid_x0, h->valid_y0, h->valid_w, h->valid_h, h->cpi_x, h->cpi_y);
    return h->info_buf;
}

TOG_OPM_API const char *opm_get_config_as_string(OpmHandler *h, OpmMsgLevel lvl) {
    (void)lvl;
    if (!h) return "";
    return "ToG Standalone [info]: Mode=TOG (Pure C99 Bit-True)\n";
}

TOG_OPM_API const char *opm_set_SIMD_extension(const char *simdId) {
    (void)simdId;
    return "SCALAR";
}

TOG_OPM_API bool opm_is_tracing_enabled(void) {
    return false;
}

/* ============================================================================
 * 6 Legacy OpmCfg Compatibility Stubs (37/37 Export Table Parity)
 * ============================================================================ */

TOG_OPM_API void opm_config_default(OpmCfg *cfg) { (void)cfg; }
TOG_OPM_API int  opm_init_default(OpmCfg *cfg, int width, int height, int preset) {
    (void)cfg; (void)width; (void)height; (void)preset; return 0;
}
TOG_OPM_API int  opm_init_preset(OpmCfg *cfg, int preset) {
    (void)cfg; (void)preset; return 0;
}
TOG_OPM_API bool opm_init_config_parameter(OpmCfg *cfg) { (void)cfg; return false; }
TOG_OPM_API int  opm_set_param(OpmCfg *cfg, const char *name, const char *value) {
    (void)cfg; (void)name; (void)value; return 0;
}
TOG_OPM_API int  opm_set_param_list(OpmCfg *cfg, int argc, char *argv[]) {
    (void)cfg; (void)argc; (void)argv; return 0;
}
