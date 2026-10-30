@echo off
setlocal

:: ============================================================
::  GestureFlow — One-Click Startup Script
::  Double-click this file OR run from terminal to start everything
:: ============================================================

set ROOT=d:\Final Year Project\GestureFlow
set DAEMON=%ROOT%\daemon\target\debug\gestureflow_daemon.exe
set CORE=%ROOT%\build\bin\Debug\gestureflow_core.exe
set PYTHON=%ROOT%\.venv\Scripts\python.exe
set AI=%ROOT%\ai\src\main_hybrid.py

title GestureFlow Launcher
cd /d "%ROOT%"

echo.
echo  ====================================================
echo   GestureFlow ^| Starting all components...
echo  ====================================================
echo.

:: Kill any old instances
echo [*] Cleaning up old instances...
taskkill /F /IM gestureflow_daemon.exe >nul 2>&1
taskkill /F /IM gestureflow_core.exe   >nul 2>&1
timeout /t 1 /nobreak >nul

:: Start Daemon (minimized, keeps running in background)
echo [1/3] Rust Daemon  (UI on http://127.0.0.1:8787)
start "GestureFlow-Daemon" /MIN "%DAEMON%"
timeout /t 3 /nobreak >nul

:: Start C++ Engine
echo [2/3] C++ Engine   (IPC on :7878)
start "GestureFlow-Core" "%CORE%"
timeout /t 4 /nobreak >nul

:: Open browser
start http://127.0.0.1:8787

:: Start Python AI in THIS window (so output stays visible, and Ctrl+C works)
echo [3/3] Gaze+Hand AI  (camera window will open)
echo.
echo  ====================================================
echo   Controls (in the camera preview window):
echo     Look at a spot for 0.4s  = cursor jumps there
echo     Move fingers              = precision hand control
echo     Pinch (hold 4 frames)     = click
echo     Wink right eye            = left-click
echo     Wink left eye             = right-click
echo     R key                     = 5-point gaze calibration
echo     Q key / Ctrl+C            = quit
echo  ====================================================
echo.

"%PYTHON%" "%AI%" --show --skip-calib

echo.
echo [GestureFlow AI stopped]
pause
