@echo off
title GestureFlow-AI
cd /d "d:\Final Year Project\GestureFlow"
echo.
echo =====================================================
echo   GestureFlow - Gaze+Hand AI Pipeline
echo =====================================================
echo   GAZE_MODE  : look at screen, hold 0.4s, cursor jumps
echo   HAND_MODE  : move fingers for precision control
echo   WINK right : left click   WINK left : right click
echo   PINCH      : click   FIST : pause cursor
echo   R key      : run 5-point gaze calibration
echo   Q key      : quit
echo =====================================================
echo.
"d:\Final Year Project\GestureFlow\.venv\Scripts\python.exe" "d:\Final Year Project\GestureFlow\ai\src\main_hybrid.py" --show --skip-calib
echo.
echo [GestureFlow AI exited]
pause
