@echo off
chcp 65001 >nul
cd /d "%~dp0"

if /I "%~1"=="--python" goto run_python_flag
if /I "%~1"=="--rust" goto run_rust

echo ========================================
echo   STALZONE Auction Monitor Launcher
echo ========================================
echo   [1] Rust + Tauri v2 (Fast Native UI)
echo   [2] Python + PySide6 (Classic)
echo ========================================
choice /C 12 /N /M "Select version [1/2]: "
if errorlevel 2 goto run_python
if errorlevel 1 goto run_rust

:run_rust
set "STALZONE_BASE_DIR=%~dp0"
if exist "rust-tauri\src-tauri\target\release\stalzone-auction-monitor.exe" (
    start "" "rust-tauri\src-tauri\target\release\stalzone-auction-monitor.exe"
    exit /b 0
)
if exist "rust-tauri\src-tauri\target\debug\stalzone-auction-monitor.exe" (
    start "" "rust-tauri\src-tauri\target\debug\stalzone-auction-monitor.exe"
    exit /b 0
)
echo Rust binary not built yet. Starting Tauri dev server...
pushd rust-tauri
npm run tauri dev
popd
if errorlevel 1 pause
exit /b %errorlevel%

:run_python_flag
shift
python main.py %1 %2 %3 %4 %5 %6 %7 %8 %9
if errorlevel 1 pause
exit /b %errorlevel%

:run_python
python main.py %*
if errorlevel 1 pause
exit /b %errorlevel%
