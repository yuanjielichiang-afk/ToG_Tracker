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
echo  ToG_Tracker One-Click Build: C99 Core + Bit-True Check + x64 libnavi.dll
echo ==============================================================================

echo.
echo [1/4] Building standalone C99 tog_core + test_bittrue (Release x64)...
cmake -S "%CCORE_DIR%" -B "%CCORE_DIR%\build" -G "Visual Studio 17 2022" -A x64
if errorlevel 1 goto :fail
cmake --build "%CCORE_DIR%\build" --config Release -- /m
if errorlevel 1 goto :fail

echo.
echo [2/4] Running Python vs C99 Bit-True verification (0 mismatch, Overflow=0)...
python "%CCORE_DIR%\test\verify_bittrue.py"
if errorlevel 1 goto :fail

echo.
echo [3/4] Building x64 Release libnavi.dll + optmouse-test.exe via legacy hook...
cmake -S "%LEGACY_DIR%" -B "%LEGACY_BUILD%" -G "Visual Studio 17 2022" -A x64 -DBUILD_SHARED_LIBS=ON -DOpenCV_DIR="%OPENCV_DIR%" -DTOG_CORE_DIR="%CCORE_DIR:\=/%"
if errorlevel 1 goto :fail
cmake --build "%LEGACY_BUILD%" --config Release --target libnavi optmouse-test -- /m
if errorlevel 1 goto :fail

echo.
echo [4/4] Staging ready-to-test package to "%DIST_DIR%"...
if not exist "%DIST_DIR%" mkdir "%DIST_DIR%"
copy /Y "%LEGACY_BUILD%\lib\Release\libnavi.dll" "%DIST_DIR%\libnavi.dll" >nul
copy /Y "%ROOT_DIR%\cfg\optmouse_tog_sample.cfg" "%DIST_DIR%\optmouse_tog.cfg" >nul
copy /Y "%ROOT_DIR%\cfg\tog_tracker.cfg" "%DIST_DIR%\tog_tracker.cfg" >nul

echo.
echo ==============================================================================
echo  BUILD AND VERIFICATION SUCCEEDED!
echo  Ready-to-use files for Mouse App:
echo    %DIST_DIR%\libnavi.dll
echo    %DIST_DIR%\optmouse_tog.cfg
echo    %DIST_DIR%\tog_tracker.cfg
echo ==============================================================================
exit /b 0

:fail
echo.
echo [ERROR] Build or verification failed! Check messages above.
exit /b 1
