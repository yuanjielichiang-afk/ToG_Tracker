@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
pushd "%~dp0"

where py >nul 2>nul
if %ERRORLEVEL%==0 (
    set "PY_CMD=py"
) else (
    set "PY_CMD=python"
)

set "GROUP=%~1"
if "%GROUP%"=="" set "GROUP=help"
set "RAW_INPUT=%~2"
if "%RAW_INPUT%"=="" set "RAW_INPUT=P3950_Circle_0.5inch_1rev_0.1ips-2.raw"
set "CFG_FILE=cfg\tog_tracker.cfg"
set "OUT_ROOT=ablation_output"

if /I "%GROUP%"=="help" goto :show_help
if /I "%GROUP%"=="-h" goto :show_help
if /I "%GROUP%"=="--help" goto :show_help
if /I "%GROUP%"=="fpn" goto :run_fpn
if /I "%GROUP%"=="filter" goto :run_filter
if /I "%GROUP%"=="numeric" goto :run_numeric
if /I "%GROUP%"=="stagec" goto :run_stagec
if /I "%GROUP%"=="coast" goto :run_coast
if /I "%GROUP%"=="postproc" goto :run_postproc
if /I "%GROUP%"=="surface" goto :run_surface
if /I "%GROUP%"=="all" goto :run_all

echo [ERROR] Unknown ablation group: %GROUP%
echo.
goto :show_help

:show_help
echo ============================================================================
echo ToG_Tracker Ablation Batch Runner (run_ablation.bat)
echo Output Root: %OUT_ROOT%\
echo ============================================================================
echo Usage:
echo   run_ablation.bat ^<group^> [raw_file_or_path]
echo.
echo Groups:
echo   fpn       - FPN/CSBC ablation: 3x7+CSBC vs 3x7 only ^(NO CSBC^) vs 3x7+Full FPN
echo   filter    - Filter ablation ^(Float^): bp3x7 vs bp5 vs bp7 vs optnavi_ctrl vs none
echo   numeric   - Bit-width ablation: float vs fixed 8b^>^>5 vs fixed 7b^>^>6 vs fixed 6b^>^>5
echo   stagec    - Stage C ablation: ae=none vs ae=raw_sum vs online=adapt vs online=cold
echo   coast     - Coasting Sharpness+Exit Hysteresis ablation ^(0/1 vs 128/1 vs 128/3 vs 96/2^)
echo   postproc  - Stage E ablation: OFF vs SupJtr_Only vs SupJtr+Hyster2
echo   surface   - Stage D ablation: manual vs auto surface classifier ^(Glass/Desk^)
echo   all       - Run all 7 ablation groups sequentially
echo   help      - Show this help message
echo.
echo Examples:
echo   run_ablation.bat fpn P3950_Circle_0.5inch_1rev_0.1ips-2.raw
echo   run_ablation.bat coast P3950_Circle_0.5inch_1rev_0.1ips-2.raw
echo   run_ablation.bat stagec "C:\Data\DATA_FAMS\FAMS_GLASS\FAMS_Glass_Circle_1.0inch_4ips.raw"
echo   run_ablation.bat all POS1-1.raw
echo ============================================================================
goto :done

:run_fpn
echo [Ablation 1/7] FPN / CSBC Axis on "%RAW_INPUT%"
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode fixed --filter bandpass3x7 --fpn-mode csbc --tag abl_fpn_csbc
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode fixed --filter bandpass3x7 --fpn-mode none --tag abl_fpn_nocsbc
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode float --filter bandpass3x7 --fpn-mode full --tag abl_fpn_full
if /I "%GROUP%"=="all" goto :run_filter
goto :done

:run_filter
echo [Ablation 2/7] Filter Kernel Axis ^(Float + CSBC^) on "%RAW_INPUT%"
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode float --filter bandpass3x7 --fpn-mode csbc --tag abl_flt_bp3x7
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode float --filter bandpass5 --fpn-mode csbc --tag abl_flt_bp5
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode float --filter bandpass7 --fpn-mode csbc --tag abl_flt_bp7
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode float --filter optnavi_ctrl --fpn-mode csbc --tag abl_flt_optnavi
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode float --filter none --no-bandpass --fpn-mode csbc --tag abl_flt_none
if /I "%GROUP%"=="all" goto :run_numeric
goto :done

:run_numeric
echo [Ablation 3/7] Numeric ^& Feature Bit-Depth Axis on "%RAW_INPUT%"
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode float --filter bandpass3x7 --fpn-mode csbc --tag abl_num_float
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode fixed --feature-bits 8 --feature-shift 5 --tag abl_num_fix8b5
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode fixed --feature-bits 7 --feature-shift 6 --tag abl_num_fix7b6
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode fixed --feature-bits 6 --feature-shift 5 --tag abl_num_fix6b5
if /I "%GROUP%"=="all" goto :run_stagec
goto :done

:run_stagec
echo [Ablation 4/7] Stage C ^(AE Scalar ^& Online CSBC^) Axis on "%RAW_INPUT%"
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode fixed --ae-scalar none --csbc-online off --tag abl_c_off
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode fixed --ae-scalar raw_sum --csbc-online off --tag abl_c_ae
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode fixed --ae-scalar raw_sum --csbc-online adapt --tag abl_c_adapt
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode fixed --ae-scalar raw_sum --csbc-online cold --tag abl_c_cold
if /I "%GROUP%"=="all" goto :run_coast
goto :done

:run_coast
echo [Ablation 5/7] Coasting Sharpness ^& Exit Hysteresis Axis on "%RAW_INPUT%"
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode fixed --coast-sharp-thd 0 --coast-exit-cnt 1 --tag abl_coast_off
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode fixed --coast-sharp-thd 128 --coast-exit-cnt 1 --tag abl_coast_s128
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode fixed --coast-sharp-thd 128 --coast-exit-cnt 3 --tag abl_coast_s128_e3
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode fixed --coast-sharp-thd 96 --coast-exit-cnt 2 --tag abl_coast_s96_e2
if /I "%GROUP%"=="all" goto :run_postproc
goto :done

:run_postproc
echo [Ablation 6/7] Stage E Output Post-Processing Axis on "%RAW_INPUT%"
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode fixed --sup-jtr 0 --hyster-mode 0 --tag abl_pp_off
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode fixed --sup-jtr 1 --hyster-mode 0 --tag abl_pp_supjtr
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode fixed --sup-jtr 1 --hyster-mode 2 --tag abl_pp_supjtr_hys2
if /I "%GROUP%"=="all" goto :run_surface
goto :done

:run_surface
echo [Ablation 7/7] Stage D Surface Classifier Axis on "%RAW_INPUT%"
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode fixed --surface-mode manual --tag abl_surf_manual
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode fixed --surface-mode auto --tag abl_surf_auto
%PY_CMD% run_normal_mode.py "%RAW_INPUT%" --cfg "%CFG_FILE%" --out-root "%OUT_ROOT%" --numeric-mode fixed --surface-mode manual --no-auto-surface --filter bandpass3x7 --tag abl_surf_force3x7
goto :done

:run_all
goto :run_fpn

:done
echo [Done] Ablation group "%GROUP%" finished. Check runs_index.csv under %OUT_ROOT%\.
popd
endlocal
