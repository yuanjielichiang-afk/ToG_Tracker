@echo off
setlocal EnableExtensions
chcp 65001 >nul
pushd "%~dp0"

where py >nul 2>nul
if %ERRORLEVEL%==0 (
    set "PY_CMD=py"
) else (
    set "PY_CMD=python"
)

echo ============================================================================
echo  2D Subpixel Angle Ablation: decomp_max (Q.6/Q.7/Q.8) vs CLZ (S9/S10/S11/S13)
echo  Output: ablation_output\subpel_decomp_max_vs_clz\
echo ============================================================================
%PY_CMD% run_subpel_angle_ablation.py
if errorlevel 1 (
    echo [ERROR] Ablation script failed!
    popd
    exit /b 1
)

echo.
echo [Done] Open ablation_output\subpel_decomp_max_vs_clz\ablation_report.md
popd
endlocal
