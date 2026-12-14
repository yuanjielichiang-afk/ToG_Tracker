/*
 * ==============================================================================
 * ToG Tracker C99 Core - Independent CPI Scaling & Output Shaping Module
 * ==============================================================================
 * Feel free to customize or optimize CPI scaling algorithms directly here!
 *
 * Physical unit conversion:
 *   dx_px       = dx_q8 / 256.0
 *   dx_inches   = dx_px * (sensor_pitch_um / 25400.0)
 *   dx_counts   = dx_inches * cpi_x
 *               = (dx_q8 * cpi_x * sensor_pitch_um) / (256 * 25400)
 *
 * Exact integer accumulator (0 cumulative rounding drift!):
 *   denom = 256 * TOG_INCH_IN_UM  (= 6,502,400)
 *   acc   = rem_num + dx_q8 * cpi * sensor_pitch_um
 *   out   = round_toward_nearest_int(acc / denom)   [or floor/trunc]
 *   rem_num = acc - out * denom
 */

#include "tog_cpi.h"
#include <string.h>

static int32_t extract_rounded_quotient(int64_t *rem_num, int64_t denom) {
    int64_t acc = *rem_num;
    int64_t half = denom >> 1;
    int64_t q;
    if (acc >= 0) {
        q = (acc + half) / denom;
    } else {
        q = -((-acc + half) / denom);
    }
    *rem_num = acc - q * denom;
    return (int32_t)q;
}

void tog_cpi_init(TogCpiScaler *sc, const TogConfig *cfg, int32_t cpi_x, int32_t cpi_y, int32_t raw_subpel_bit) {
    memset(sc, 0, sizeof(*sc));
    sc->mode            = cfg ? cfg->cpi_scaling_mode : TOG_CPI_MODE_RATIO_Q16;
    sc->sensor_pitch_um = (cfg && cfg->sensor_pitch_um > 0) ? cfg->sensor_pitch_um : 30;
    sc->out_iir_shift   = cfg ? cfg->cpi_out_iir_shift : 0;
    sc->auto_iir_thd0   = (cfg && cfg->cpi_auto_iir_thd0 > 0) ? cfg->cpi_auto_iir_thd0 : 800;
    sc->auto_iir_thd1   = (cfg && cfg->cpi_auto_iir_thd1 > 0) ? cfg->cpi_auto_iir_thd1 : 2400;
    sc->invert_axis_x   = cfg ? cfg->invert_axis_x : 0;
    sc->invert_axis_y   = cfg ? cfg->invert_axis_y : 0;
    sc->swap_axis_xy    = cfg ? cfg->swap_axis_xy : 0;
    sc->raw_subpel_bit  = (raw_subpel_bit >= 0 && raw_subpel_bit <= 8) ? raw_subpel_bit : 4;
    tog_cpi_set_cpi(sc, cpi_x, cpi_y);
}

void tog_cpi_set_cpi(TogCpiScaler *sc, int32_t cpi_x, int32_t cpi_y) {
    if (!sc) return;
    sc->cpi_x = (cpi_x > 0) ? cpi_x : 0;
    sc->cpi_y = (cpi_y > 0) ? cpi_y : sc->cpi_x;
    if (sc->mode == TOG_CPI_MODE_AUTO_IIR) {
        int32_t c = (sc->cpi_x > sc->cpi_y) ? sc->cpi_x : sc->cpi_y;
        if (c < sc->auto_iir_thd0)      sc->active_iir_shift = 0;
        else if (c < sc->auto_iir_thd1) sc->active_iir_shift = 1;
        else                            sc->active_iir_shift = 2;
    } else if (sc->mode == TOG_CPI_MODE_SMOOTH_IIR) {
        sc->active_iir_shift = (sc->out_iir_shift > 0) ? sc->out_iir_shift : 0;
    } else {
        sc->active_iir_shift = 0;
    }
    tog_cpi_reset_remainders(sc);
}

void tog_cpi_reset_remainders(TogCpiScaler *sc) {
    if (!sc) return;
    sc->rem_num_x    = 0;
    sc->rem_num_y    = 0;
    sc->iir_rem_x    = 0;
    sc->iir_rem_y    = 0;
    sc->raw_rem_x_q8 = 0;
    sc->raw_rem_y_q8 = 0;
}

void tog_cpi_scale(
    TogCpiScaler *sc, int32_t dx_q8, int32_t dy_q8,
    int32_t *out_count_x, int32_t *out_count_y)
{
    int32_t ix = dx_q8;
    int32_t iy = dy_q8;
    if (sc->swap_axis_xy) {
        int32_t tmp = ix; ix = iy; iy = tmp;
    }
    if (sc->invert_axis_x) ix = -ix;
    if (sc->invert_axis_y) iy = -iy;

    int32_t ox = 0, oy = 0;

    if (sc->mode == TOG_CPI_MODE_RAW_SUBPEL || sc->cpi_x <= 0) {
        /* Native subpixel output (Q.raw_subpel_bit, e.g., 1/16 px when bit=4) with exact Q.8 remainder */
        int sh = 8 - sc->raw_subpel_bit;
        if (sh <= 0) {
            ox = ix << (-sh);
            oy = iy << (-sh);
        } else {
            int64_t denom = ((int64_t)1) << sh;
            int64_t acc_x = (int64_t)sc->raw_rem_x_q8 + ix;
            int64_t acc_y = (int64_t)sc->raw_rem_y_q8 + iy;
            ox = extract_rounded_quotient(&acc_x, denom);
            oy = extract_rounded_quotient(&acc_y, denom);
            sc->raw_rem_x_q8 = (int32_t)acc_x;
            sc->raw_rem_y_q8 = (int32_t)acc_y;
        }
    } else {
        /* Exact rational CPI scaling with zero cumulative drift */
        const int64_t denom = ((int64_t)256) * TOG_INCH_IN_UM;
        sc->rem_num_x += (int64_t)ix * sc->cpi_x * sc->sensor_pitch_um;
        sc->rem_num_y += (int64_t)iy * sc->cpi_y * sc->sensor_pitch_um;
        ox = extract_rounded_quotient(&sc->rem_num_x, denom);
        oy = extract_rounded_quotient(&sc->rem_num_y, denom);

        if ((sc->mode == TOG_CPI_MODE_SMOOTH_IIR || sc->mode == TOG_CPI_MODE_AUTO_IIR) && sc->active_iir_shift > 0) {
            int sh = sc->active_iir_shift;
            int32_t rx = sc->iir_rem_x + ox;
            int32_t ry = sc->iir_rem_y + oy;
            int32_t sx = (rx >= 0) ? (rx >> sh) : -((-rx) >> sh);
            int32_t sy = (ry >= 0) ? (ry >> sh) : -((-ry) >> sh);
            sc->iir_rem_x = rx - sx;
            sc->iir_rem_y = ry - sy;
            ox = sx;
            oy = sy;
        }
    }

    if (out_count_x) *out_count_x = ox;
    if (out_count_y) *out_count_y = oy;
}
