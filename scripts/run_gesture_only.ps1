# GestureFlow - Gesture Control Only Launcher
# No UI, no daemon. Just C++ engine + Python AI = cursor control.

$root    = "d:\Final Year Project\GestureFlow"
$core    = "$root\build\bin\Debug\gestureflow_core.exe"
$python  = "$root\.venv\Scripts\python.exe"
$ai      = "$root\ai\src\main.py"

Write-Host "=====================================================" -ForegroundColor Cyan
Write-Host "  GestureFlow - Gesture Cursor Control" -ForegroundColor Cyan
Write-Host "=====================================================" -ForegroundColor Cyan

# Kill stale instances
Stop-Process -Name "gestureflow_core" -Force -ErrorAction SilentlyContinue
Stop-Process -Name "python"           -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 500

# Step 1: Start C++ engine in its own window, minimised
if (Test-Path $core) {
    Write-Host "Starting C++ engine (minimised)..." -ForegroundColor Yellow
    Start-Process -FilePath $core -WindowStyle Minimized
} else {
    Write-Host "ERROR: C++ engine not found at: $core" -ForegroundColor Red
    Write-Host "Run scripts\build_core.ps1 first." -ForegroundColor Red
    pause
    exit 1
}

# Wait for C++ engine to bind port 7878
Write-Host "Waiting 3s for C++ engine to start..." -ForegroundColor DarkGray
Start-Sleep -Seconds 3

# Step 2: Start Python AI in a visible window with camera feed
if (Test-Path $python) {
    Write-Host "Starting Python AI with camera window..." -ForegroundColor Yellow
    Write-Host ""
    Write-Host "  GESTURES:" -ForegroundColor White
    Write-Host "  - Point index finger   = Move cursor" -ForegroundColor White
    Write-Host "  - Pinch (thumb+index)  = Left click / drag" -ForegroundColor White
    Write-Host "  - Fist / lower hand    = Release / pause" -ForegroundColor White
    Write-Host ""
    Write-Host "  The camera window will open. Press Q in it to quit." -ForegroundColor DarkGray
    Write-Host ""
    Start-Process -FilePath $python `
                  -ArgumentList $ai, "--show" `
                  -WindowStyle Normal
} else {
    Write-Host "ERROR: Python venv not found at: $python" -ForegroundColor Red
    Write-Host "Run scripts\setup_python_env.ps1 first." -ForegroundColor Red
    pause
    exit 1
}

Write-Host "GestureFlow is running!" -ForegroundColor Green
Write-Host "Look for the 'GestureFlow AI Feed' window on your taskbar." -ForegroundColor Cyan
