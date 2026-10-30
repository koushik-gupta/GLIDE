@echo off
title GestureFlow-Daemon
cd /d "d:\Final Year Project\GestureFlow"
echo Starting GestureFlow Daemon...
echo Logs will appear here. Leave this window open.
echo.
"d:\Final Year Project\GestureFlow\daemon\target\debug\gestureflow_daemon.exe"
echo.
echo [DAEMON EXITED - see error above]
pause
