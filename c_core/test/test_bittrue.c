/*
 * ==============================================================================
 * ToG Tracker C99 Core - Python vs C99 Bit-True Golden Verifier & Benchmark
 * ==============================================================================
 */

#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <stdbool.h>
#include <string.h>

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
static double now_us(void) {
    static LARGE_INTEGER freq = {0};
    if (freq.QuadPart == 0) QueryPerformanceFrequency(&freq);
    LARGE_INTEGER t;
    QueryPerformanceCounter(&t);
    return (double)t.QuadPart * 1e6 / (double)freq.QuadPart;
}
#else
#include <time.h>
static double now_us(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec * 1e6 + (double)ts.tv_nsec * 1e-3;
}
#endif

#include "tog_config.h"
#include "tog_tracker.h"
#include "tog_cpi.h"

int main(int argc, char **argv) {
    const char *cfg_path    = NULL;
    const char *raw_bin     = NULL;
    const char *bs_csv      = NULL;
    const char *golden_csv  = NULL;
    int width = 0, height = 0, num_frames = 0;
    int32_t bg_cal = 0;
    int lift_frame = -1;

    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--cfg") == 0 && i + 1 < argc)             cfg_path = argv[++i];
        else if (strcmp(argv[i], "--raw-bin") == 0 && i + 1 < argc)    raw_bin = argv[++i];
        else if (strcmp(argv[i], "--bs-csv") == 0 && i + 1 < argc)     bs_csv = argv[++i];
        else if (strcmp(argv[i], "--golden-csv") == 0 && i + 1 < argc) golden_csv = argv[++i];
        else if (strcmp(argv[i], "--width") == 0 && i + 1 < argc)      width = atoi(argv[++i]);
        else if (strcmp(argv[i], "--height") == 0 && i + 1 < argc)     height = atoi(argv[++i]);
        else if (strcmp(argv[i], "--frames") == 0 && i + 1 < argc)     num_frames = atoi(argv[++i]);
        else if (strcmp(argv[i], "--bg-cal") == 0 && i + 1 < argc)     bg_cal = atoi(argv[++i]);
        else if (strcmp(argv[i], "--lift-frame") == 0 && i + 1 < argc) lift_frame = atoi(argv[++i]);
    }

    if (!raw_bin || !golden_csv || width <= 0 || height <= 0 || num_frames <= 0) {
        fprintf(stderr, "Usage: test_bittrue --cfg <cfg> --raw-bin <bin> --width W --height H --frames N [--bs-csv bs.csv] [--bg-cal K] --golden-csv golden.csv\n");
        return 2;
    }

    TogConfig cfg;
    tog_config_set_defaults(&cfg);
    if (cfg_path && !tog_config_load_file(&cfg, cfg_path)) {
        fprintf(stderr, "[ERROR] Failed to open cfg: %s\n", cfg_path);
        return 2;
    }

    int32_t bs_buf[TOG_MAX_CSBC_GRID];
    const int32_t *bs_ptr = NULL;
    if (bs_csv && bs_csv[0]) {
        int32_t max_lag = 4;
        if (!tog_load_bs_csv(bs_csv, bs_buf, &max_lag)) {
            fprintf(stderr, "[ERROR] Failed to load bs_csv: %s\n", bs_csv);
            return 2;
        }
        cfg.csbc_max_lag = max_lag;
        bs_ptr = bs_buf;
    }

    FILE *fbin = fopen(raw_bin, "rb");
    if (!fbin) {
        fprintf(stderr, "[ERROR] Failed to open raw bin: %s\n", raw_bin);
        return 2;
    }
    size_t frame_elems = (size_t)width * (size_t)height;
    size_t total_elems = frame_elems * (size_t)num_frames;
    int16_t *frames = (int16_t *)malloc(total_elems * sizeof(int16_t));
    if (!frames) {
        fclose(fbin);
        fprintf(stderr, "[ERROR] OOM allocating frames\n");
        return 2;
    }
    size_t nread = fread(frames, sizeof(int16_t), total_elems, fbin);
    fclose(fbin);
    if (nread != total_elems) {
        free(frames);
        fprintf(stderr, "[ERROR] Short read: got %zu, expected %zu\n", nread, total_elems);
        return 2;
    }

    FILE *fgold = fopen(golden_csv, "r");
    if (!fgold) {
        free(frames);
        fprintf(stderr, "[ERROR] Failed to open golden csv: %s\n", golden_csv);
        return 2;
    }

    static TogTracker tracker;
    tog_tracker_init(&tracker, &cfg, bs_ptr, bg_cal);

    char line[512];
    /* Skip header */
    if (!fgets(line, (int)sizeof(line), fgold)) {
        fclose(fgold);
        free(frames);
        fprintf(stderr, "[ERROR] Empty golden csv\n");
        return 2;
    }

    int mismatches = 0;
    double sum_us = 0.0;
    double max_us = 0.0;

    for (int f = 0; f < num_frames; ++f) {
        if (!fgets(line, (int)sizeof(line), fgold)) {
            fprintf(stderr, "[ERROR] Golden csv ended early at frame %d\n", f);
            mismatches++;
            break;
        }
        int g_frame = 0, g_dx = 0, g_dy = 0, g_gx = 0, g_gy = 0, g_score = 0, g_kf = 0, g_surf = 0, g_csbc = 0;
        if (sscanf(line, "%d,%d,%d,%d,%d,%d,%d,%d,%d",
                   &g_frame, &g_dx, &g_dy, &g_gx, &g_gy, &g_score, &g_kf, &g_surf, &g_csbc) < 7) {
            fprintf(stderr, "[ERROR] Bad golden csv line at frame %d: %s\n", f, line);
            mismatches++;
            break;
        }

        if (lift_frame >= 0 && f == lift_frame) {
            tog_tracker_on_lift_land(&tracker);
        }
        TogStepResult res;
        double t0 = now_us();
        bool ok = tog_tracker_step(&tracker, frames + (size_t)f * frame_elems, width, height, width, f, &res);
        double dt = now_us() - t0;
        sum_us += dt;
        if (dt > max_us) max_us = dt;

        if (!ok) {
            fprintf(stderr, "[ERROR] tog_tracker_step returned false at frame %d\n", f);
            mismatches++;
            break;
        }

        if (res.out_dx_q8 != g_dx ||
            res.out_dy_q8 != g_dy ||
            res.out_global_x_q8 != g_gx ||
            res.out_global_y_q8 != g_gy ||
            res.best_score != g_score ||
            (res.kf_updated ? 1 : 0) != g_kf ||
            (int)res.active_surface != g_surf ||
            (int)res.csbc_state != g_csbc) {
            if (mismatches < 10) {
                fprintf(stderr,
                    "[MISMATCH] f=%d: C(dx=%d,dy=%d,gx=%d,gy=%d,sc=%d,kf=%d,surf=%d,csbc=%d) vs PY(dx=%d,dy=%d,gx=%d,gy=%d,sc=%d,kf=%d,surf=%d,csbc=%d)\n",
                    f, res.out_dx_q8, res.out_dy_q8, res.out_global_x_q8, res.out_global_y_q8,
                    res.best_score, res.kf_updated ? 1 : 0, (int)res.active_surface, (int)res.csbc_state,
                    g_dx, g_dy, g_gx, g_gy, g_score, g_kf, g_surf, g_csbc);
            }
            mismatches++;
        }
    }

    fclose(fgold);
    free(frames);

    /* Quick CPI Scaler zero-drift unit check (with default InvertAxisX/Y=1 => -5625 counts) */
    TogCpiScaler sc;
    tog_cpi_init(&sc, &cfg, 1600, 1600, 4);
    int64_t sum_cx = 0;
    /* Exact 30 steps of 25400 Q.8 = 3.515625 inch => +/-5625 counts @1600 CPI */
    for (int k = 0; k < 30; ++k) {
        int32_t cx = 0, cy = 0;
        tog_cpi_scale(&sc, 25400, 0, &cx, &cy);
        sum_cx += cx;
    }
    int64_t exp_cx = cfg.invert_axis_x ? -5625 : 5625;
    bool cpi_ok = (sum_cx == exp_cx);

    double avg_us = sum_us / (double)num_frames;
    printf("[BITTRUE] frames=%d | mismatches=%d | overflow=%u | avg_us=%.2f | max_us=%.2f | max_evals=%d | cpi_check=%s (got=%lld, exp=%lld)\n",
           num_frames, mismatches, tracker.overflow_count, avg_us, max_us,
           tracker.max_corr_evals_per_frame, cpi_ok ? "PASS" : "FAIL", (long long)sum_cx, (long long)exp_cx);

    return (mismatches == 0 && tracker.overflow_count == 0 && cpi_ok) ? 0 : 1;
}
