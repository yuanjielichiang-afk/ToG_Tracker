/*
 * ==============================================================================
 * ToG Tracker C99 Core - Independent CPI Scaling & Output Shaping Module
 * ==============================================================================
 * Owned 100% inside ToG_Tracker/c_core so you can freely tune or replace
 * CPI scaling, remainder accumulation, and output smoothing without touching
 * legacy C:\git code.
 */

#ifndef TOG_CPI_H
#define TOG_CPI_H

#include <stdint.h>
#include "tog_config.h"

#ifdef __cplusplus
extern "C" {
#endif

#define TOG_INCH_IN_UM  25400

typedef struct {
    TogCpiScalingMode mode;
    int32_t           sensor_pitch_um; /* e.g. 30 um => 25400/30 = 846.67 px/in */
    int32_t           cpi_x;           /* 0 => native subpixel output */
    int32_t           cpi_y;
    int32_t           raw_subpel_bit;  /* Used only when cpi==0 (default 4 = 1/16 px) */
    int32_t           out_iir_shift;   /* For TOG_CPI_MODE_SMOOTH_IIR */
    int32_t           auto_iir_thd0;   /* For TOG_CPI_MODE_AUTO_IIR */
    int32_t           auto_iir_thd1;
    int32_t           active_iir_shift;
    int32_t           invert_axis_x;
    int32_t           invert_axis_y;
    int32_t           swap_axis_xy;

    /* Exact fractional remainder accumulators (zero cumulative drift) */
    int64_t           rem_num_x;       /* Numerator remainder in (px_q8 * cpi * pitch_um) domain */
    int64_t           rem_num_y;
    int32_t           iir_rem_x;       /* Remainder for SMOOTH_IIR */
    int32_t           iir_rem_y;
    int32_t           raw_rem_x_q8;    /* Remainder for RAW_SUBPEL */
    int32_t           raw_rem_y_q8;
} TogCpiScaler;

void tog_cpi_init(TogCpiScaler *sc, const TogConfig *cfg, int32_t cpi_x, int32_t cpi_y, int32_t raw_subpel_bit);
void tog_cpi_set_cpi(TogCpiScaler *sc, int32_t cpi_x, int32_t cpi_y);
void tog_cpi_reset_remainders(TogCpiScaler *sc);

/*
 * Convert per-frame Q.8 pixel displacement into integer mouse counts (OpmDelta).
 * Preserves exact fractional remainder across frames so slow motion never drops counts.
 */
void tog_cpi_scale(
    TogCpiScaler *sc, int32_t dx_q8, int32_t dy_q8,
    int32_t *out_count_x, int32_t *out_count_y);

#ifdef __cplusplus
}
#endif

#endif /* TOG_CPI_H */
