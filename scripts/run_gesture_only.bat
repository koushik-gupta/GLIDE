@echo off
title GestureFlow - Cursor Control
cd /d "d:\Final Year Project\GestureFlow"
echo.
echo  =====================================================
echo   GestureFlow - Cursor Control (No UI)
echo  =====================================================
echo.
echo  Starting C++ Engine (IPC on port 7878)...
start "GestureFlow-Core" /min "d:\Final Year Project\GestureFlow\build\bin\Debug\gestureflow_core.exe"
echo  Waiting 3 seconds for engine to bind port 7878...
timeout /t 3 /nobreak >nul
echo.
echo  Starting Python AI (camera + gesture detection)...
echo  Show debug window with live hand skeleton: --show flag is ON
echo.
"d:\Final Year Project\GestureFlow\.venv\Scripts\python.exe" "d:\Final Year Project\GestureFlow\ai\src\main.py" --show
echo.
echo [AI LAYER EXITED - press any key to close]
pause
