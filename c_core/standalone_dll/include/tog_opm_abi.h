/*
 * ==============================================================================
 * ToG Standalone DLL - 100% Binary-Compatible C ABI Header (37 Exports)
 * ==============================================================================
 * Clean-room C99 ABI header matching the host Mouse App binary interface.
 * Zero OpenCV, zero C++ runtime dependencies.
 */

#ifndef TOG_OPM_ABI_H
#define TOG_OPM_ABI_H

#include <stdint.h>
#include <stdbool.h>
#include <stdarg.h>

#if defined(_WIN32)
#  if defined(TOG_DLL_EXPORTS)
#    define TOG_OPM_API __declspec(dllexport)
#  else
#    define TOG_OPM_API __declspec(dllimport)
#  endif
#else
#  define TOG_OPM_API __attribute__((visibility("default")))
#endif

#ifdef __cplusplus
extern "C" {
#endif

typedef int16_t Pel;
typedef struct OpmHandler OpmHandler;
typedef struct OpmCfg OpmCfg;

typedef void (*OpmLoggingCallback)(void *, int, const char *, va_list);
typedef char (*OpmWriteExpoCallback)(int);
typedef char (*OpmWriteGainCallback)(int);
typedef char (*OpmReadExpoCallback)(int *);
typedef char (*OpmReadGainCallback)(int *);

typedef enum ErrorCodes {
    OPM_OK                   = 0,
    OPM_NOT_READY            = 1,
    OPM_SKIP_FRAME           = 2,
    OPM_PARAM_INFO           = 10,
    OPM_ERR_UNSPECIFIED      = -1,
    OPM_ERR_INITIALIZE       = -2,
    OPM_ERR_ALLOCATE         = -3,
    OPM_NOT_ENOUGH_MEM       = -5,
    OPM_ERR_PARAMETER        = -7,
    OPM_ERR_PARAM_NAME       = -8,
    OPM_ERR_PARAM_VALUE      = -9,
    OPM_ERR_NOT_SUPPORTED    = -10,
    OPM_ERR_RESTART_REQUIRED = -11,
    OPM_ERR_CPU              = -30
} ErrorCodes;

typedef enum OpmMsgLevel {
    OPM_SILENT  = 0,
    OPM_ERROR   = 1,
    OPM_WARNING = 2,
    OPM_INFO    = 3,
    OPM_NOTICE  = 4,
    OPM_VERBOSE = 5,
    OPM_DETAILS = 6
} OpmMsgLevel;

typedef enum OpmPlotMode {
    OPM_PLOT_OFF          = 0,
    OPM_PLOT_RUNTIME      = 1,
    OPM_PLOT_ONCE         = 2,
    OPM_PLOT_ONCE_NO_WAIT = 3
} OpmPlotMode;

typedef struct Plane {
    Pel  *ptr;
    int   width;
    int   height;
    int   stride;
    int   bd;
    int   ts;
    int   aeIdx;
    float ratio;
} Plane;

typedef struct {
    int x, y;
} OpmDelta;

typedef struct {
    int      nFrames;
    OpmDelta curVel;
    OpmDelta unitCurVel;
    int      sumAbsFeat;
    int      autoCor;
    int      maxCrossCor;
    char     updateFrame;
    int      powerState;
    int      liftState;
    int      naviState;
    int      hardState;
    int      featUBCnt;
    int      featLBCnt;
    int      featMax;
    int      featMin;
    int      alignShiftBit;
    int      yMean8;
    int      yFarMean8;
    int      yNearMean8;
    int      yDiffMaxMean8;
    char     latchLift;
    char     latchLowTexture;
    int      dbgMsg[64];
} OpmIntStat;

typedef struct {
    uint8_t op_state;
    uint8_t is_lifted;
    uint8_t is_lowtexture;
    uint8_t idx_speed;
    uint8_t idx_iq_autoCor;
    uint8_t idx_iq_sumAbsFeat0;
    uint8_t idx_iq_sumAbsFeat1;
    uint8_t idx_shutter;
    uint8_t mean8;
    int16_t delta_x;
    int16_t delta_y;
} OpmUsrStat;

typedef struct {
    const char *m_inputFileName;
    const char *m_outKeyName;
    bool        m_isTrackOut;
    int         m_frameNum;
    int         m_frameSkip;
    int         m_frameIdStart;
    int         m_framesToBeEncoded;
    bool        m_showVersion;
    bool        m_showHelp;
    OpmPlotMode m_plotMode;
} OpmAppParam;

/* 31 primary SDK exports */
TOG_OPM_API OpmHandler *optmouse_create(void);
TOG_OPM_API ErrorCodes  optmouse_parse_config(OpmHandler *, int argc, char *argv[], void *msgCtx, OpmLoggingCallback msgFnc);
TOG_OPM_API ErrorCodes  optmouse_open(OpmHandler *, int frameRate);
TOG_OPM_API ErrorCodes  optmouse_close(OpmHandler *);
TOG_OPM_API ErrorCodes  optmouse_perform(OpmHandler *, Plane *, OpmDelta *);
TOG_OPM_API ErrorCodes  optmouse_get_appconfig(OpmHandler *, OpmAppParam *);
TOG_OPM_API ErrorCodes  optmouse_set_aeag_callback(OpmHandler *, OpmWriteExpoCallback, OpmWriteGainCallback, OpmReadExpoCallback, OpmReadGainCallback);

TOG_OPM_API const char *opm_get_version(OpmHandler *);
TOG_OPM_API const char *opm_get_last_error(OpmHandler *);
TOG_OPM_API const char *opm_get_optmouse_information(void);
TOG_OPM_API bool        opm_get_debug_points(OpmHandler *, void **prd_pts, void **det_pts, void **upd_fns);
TOG_OPM_API bool        opm_get_stats(OpmHandler *, OpmIntStat *, OpmUsrStat *);
TOG_OPM_API bool        opm_set_cpi(OpmHandler *, const int cpix, const int cpiy);
TOG_OPM_API bool        opm_set_surface_filter_mode(OpmHandler *, const char *filterList, const char *customFilterName);
TOG_OPM_API bool        opm_set_align_shift_mode(OpmHandler *, const int mode);
TOG_OPM_API bool        opm_set_interpolation_mode(OpmHandler *, const int mode);
TOG_OPM_API bool        opm_set_raw_image_size(OpmHandler *, const int width, const int height, const int bitdepth);
TOG_OPM_API bool        opm_get_raw_image_size(OpmHandler *, int *width, int *height, int *bitdepth);
TOG_OPM_API bool        opm_set_ae_software_simulation(OpmHandler *, int yTarget, int yMrgIn, int minIdx, int maxIdx, int x0, int y0, int width, int height);
TOG_OPM_API bool        opm_get_ae_configuration(OpmHandler *, int *yTarget, int *yMrgIn, int *minIdx, int *maxIdx, int *x0, int *y0, int *width, int *height);
TOG_OPM_API bool        opm_get_ae_index(OpmHandler *, int *index);
TOG_OPM_API bool        opm_turnoff_ae_software_simulation(OpmHandler *);
TOG_OPM_API int         opm_print_summary(OpmHandler *);
TOG_OPM_API bool        opm_get_verbosity(OpmHandler *, OpmMsgLevel *);
TOG_OPM_API bool        opm_set_output_keyname(OpmHandler *, const char *name);
TOG_OPM_API const char *opm_get_error_msg(int nRet);
TOG_OPM_API const char *opm_get_compile_info_string(void);
TOG_OPM_API const char *opm_get_app_config_as_string(OpmHandler *, OpmMsgLevel);
TOG_OPM_API const char *opm_get_config_as_string(OpmHandler *, OpmMsgLevel);
TOG_OPM_API const char *opm_set_SIMD_extension(const char *simdId);
TOG_OPM_API bool        opm_is_tracing_enabled(void);

/* 6 legacy OpmCfg compatibility exports (completing the full 37-export table) */
TOG_OPM_API void opm_config_default(OpmCfg *cfg);
TOG_OPM_API int  opm_init_default(OpmCfg *cfg, int width, int height, int preset);
TOG_OPM_API int  opm_init_preset(OpmCfg *cfg, int preset);
TOG_OPM_API bool opm_init_config_parameter(OpmCfg *cfg);
TOG_OPM_API int  opm_set_param(OpmCfg *cfg, const char *name, const char *value);
TOG_OPM_API int  opm_set_param_list(OpmCfg *cfg, int argc, char *argv[]);

#ifdef __cplusplus
}
#endif

#endif /* TOG_OPM_ABI_H */
