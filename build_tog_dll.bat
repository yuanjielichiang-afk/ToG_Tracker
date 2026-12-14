@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul

set "ROOT_DIR=%~dp0"
if "%ROOT_DIR:~-1%"=="\" set "ROOT_DIR=%ROOT_DIR:~0,-1%"
set "CCORE_DIR=%ROOT_DIR%\c_core"
set "LEGACY_DIR=C:\git"
set "LEGACY_BUILD=%LEGACY_DIR%\build_tog_dll"
set "OPENCV_DIR=C:/opencvlib/opencv/build"
set "DIST_DIR=%ROOT_DIR%\dist_dll"

echo ==============================================================================
echo  ToG_Tracker One-Click Build:
echo    1) Pure C99 tog_core + Python Bit-True Check (0 mismatch, Overflow=0)
echo    2) Plan B Standalone Zero-OpenCV x64 libnavi.dll (~70 KB, 100%% self-contained)
echo    3) Plan A Legacy-Hook x64 libnavi.dll (optional, when C:\git is present)
echo ==============================================================================

echo.
echo [1/4] Building C99 tog_core + test_bittrue + Plan B standalone libnavi.dll...
cmake -S "%CCORE_DIR%" -B "%CCORE_DIR%\build" -G "Visual Studio 17 2022" -A x64 -DTOG_BUILD_TESTS=ON -DTOG_BUILD_STANDALONE_DLL=ON
if errorlevel 1 goto :fail
cmake --build "%CCORE_DIR%\build" --config Release -- /m
if errorlevel 1 goto :fail

echo.
echo [2/4] Running Python vs C99 Bit-True + Standalone Host Simulator tests...
python "%CCORE_DIR%\test\verify_bittrue.py"
if errorlevel 1 goto :fail
python "%CCORE_DIR%\test\verify_standalone_dll.py"
if errorlevel 1 goto :fail
python "%CCORE_DIR%\test\test_landing_skating.py"
if errorlevel 1 goto :fail

echo.
echo [3/4] Staging Plan B Standalone Zero-OpenCV package...
if not exist "%DIST_DIR%\plan_b_standalone" mkdir "%DIST_DIR%\plan_b_standalone"
copy /Y "%CCORE_DIR%\build\standalone_dll\Release\libnavi.dll" "%DIST_DIR%\plan_b_standalone\libnavi.dll" >nul
copy /Y "%ROOT_DIR%\cfg\optmouse_tog_sample.cfg" "%DIST_DIR%\plan_b_standalone\optmouse_tog.cfg" >nul
copy /Y "%ROOT_DIR%\cfg\tog_tracker.cfg" "%DIST_DIR%\plan_b_standalone\tog_tracker.cfg" >nul

echo.
echo [4/4] Building optional Plan A Legacy-Hook libnavi.dll (for basic vs tog A/B)...
if exist "%LEGACY_DIR%\CMakeLists.txt" (
    cmake -S "%LEGACY_DIR%" -B "%LEGACY_BUILD%" -G "Visual Studio 17 2022" -A x64 -DBUILD_SHARED_LIBS=ON -DOpenCV_DIR="%OPENCV_DIR%" -DTOG_CORE_DIR="%CCORE_DIR:\=/%"
    if errorlevel 1 goto :fail
    cmake --build "%LEGACY_BUILD%" --config Release --target libnavi optmouse-test -- /m
    if errorlevel 1 goto :fail
    if not exist "%DIST_DIR%\plan_a_legacy_hook" mkdir "%DIST_DIR%\plan_a_legacy_hook"
    copy /Y "%LEGACY_BUILD%\lib\Release\libnavi.dll" "%DIST_DIR%\plan_a_legacy_hook\libnavi.dll" >nul
    copy /Y "%ROOT_DIR%\cfg\optmouse_tog_sample.cfg" "%DIST_DIR%\plan_a_legacy_hook\optmouse_tog.cfg" >nul
    copy /Y "%ROOT_DIR%\cfg\tog_tracker.cfg" "%DIST_DIR%\plan_a_legacy_hook\tog_tracker.cfg" >nul
) else (
    echo [INFO] %LEGACY_DIR% not found; skipped Plan A build. Plan B standalone DLL is ready.
)

echo.
echo ==============================================================================
echo  BUILD AND VERIFICATION SUCCEEDED
echo  [Recommended - Plan B Zero-OpenCV Standalone DLL (~70 KB)]:
echo    %DIST_DIR%\plan_b_standalone\libnavi.dll
echo    %DIST_DIR%\plan_b_standalone\optmouse_tog.cfg
echo    %DIST_DIR%\plan_b_standalone\tog_tracker.cfg
echo  [Optional - Plan A Legacy-Hook DLL (supports OptmouseMode: basic vs tog)]:
echo    %DIST_DIR%\plan_a_legacy_hook\libnavi.dll
echo ==============================================================================
exit /b 0

:fail
echo.
echo [ERROR] Build or verification failed! Check messages above.
exit /b 1
