# GestureFlow - One-Click Dev Launcher v2
# Starts: Rust Daemon -> C++ Engine -> Python AI (Hybrid Gaze+Hand)
# Usage:  powershell -ExecutionPolicy Bypass -File scripts\run_dev.ps1
# Args:   -SkipCalib   Skip the 5-point gaze calibration
#         -GazeOnly    Run AI without C++ engine (gaze+wink only)
#         -NoShow      Run AI headless (no camera preview window)

param(
    [switch]$SkipCalib,
    [switch]$GazeOnly,
    [switch]$NoShow
)

$root      = "d:\Final Year Project\GestureFlow"
$daemonExe = "$root\daemon\target\debug\gestureflow_daemon.exe"
$coreExe   = "$root\build\bin\Debug\gestureflow_core.exe"
$venv      = "$root\.venv\Scripts\python.exe"

# -- Build the Python AI args -----------------------------------------------
$aiArgs = "`"$root\ai\src\main_hybrid.py`""
if ($SkipCalib) { $aiArgs += " --skip-calib" }
if ($GazeOnly)  { $aiArgs += " --gaze-only"  }
if (-not $NoShow) { $aiArgs += " --show" }

# -- Kill stale instances ---------------------------------------------------
Write-Host ""
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  GestureFlow - Development Launcher" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "Stopping any existing GestureFlow processes..." -ForegroundColor DarkGray
Stop-Process -Name "gestureflow_daemon" -Force -ErrorAction SilentlyContinue
Stop-Process -Name "gestureflow_core"   -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 600

# -- 1. Rust Daemon (Settings UI on :8787) ---------------------------------
if (Test-Path $daemonExe) {
    Write-Host "[1/3] Starting Rust daemon (UI on :8787)..." -ForegroundColor Yellow
    Start-Process -FilePath "cmd.exe" `
                  -ArgumentList "/k", "title GestureFlow-Daemon && `"$daemonExe`"" `
                  -WorkingDirectory $root -WindowStyle Normal
    Start-Sleep -Seconds 2
} else {
    Write-Host "[1/3] SKIP: Daemon not built (run: cd daemon; cargo build)" -ForegroundColor DarkGray
}

# -- 2. C++ Engine (IPC on :7878) ------------------------------------------
if (Test-Path $coreExe) {
    Write-Host "[2/3] Starting C++ engine (IPC on :7878)..." -ForegroundColor Yellow
    Start-Process -FilePath "cmd.exe" `
                  -ArgumentList "/k", "title GestureFlow-Core && `"$coreExe`"" `
                  -WorkingDirectory $root -WindowStyle Normal
    Write-Host "      Waiting 2s for IPC server to bind port 7878..." -ForegroundColor DarkGray
    Start-Sleep -Seconds 2
} else {
    Write-Host "[2/3] SKIP: C++ engine not built (run: scripts\build_core.ps1)" -ForegroundColor DarkGray
}

# -- 3. Python AI - Hybrid Gaze+Hand ---------------------------------------
if (Test-Path $venv) {
    Write-Host "[3/3] Starting Python AI (Hybrid Gaze+Hand)..." -ForegroundColor Yellow
    Write-Host "      $aiArgs" -ForegroundColor DarkGray
    Start-Process -FilePath "cmd.exe" `
                  -ArgumentList "/k", "title GestureFlow-AI && `"$venv`" $aiArgs" `
                  -WorkingDirectory $root -WindowStyle Normal
} else {
    Write-Host "[3/3] SKIP: Python venv not found (run: scripts\setup_python_env.ps1)" -ForegroundColor DarkGray
}

Write-Host ""
Write-Host "All components launched in separate windows." -ForegroundColor Green
Write-Host ""

# -- Health check: wait for daemon -----------------------------------------
Start-Sleep -Seconds 3
$up = $false
try {
    $resp = Invoke-WebRequest -Uri "http://127.0.0.1:8787/api/status" `
                              -UseBasicParsing -TimeoutSec 4
    $up   = ($resp.StatusCode -eq 200)
} catch { $up = $false }

if ($up) {
    Write-Host "[OK] Daemon is UP on :8787" -ForegroundColor Green
} else {
    Write-Host "[WARN] Daemon not yet reachable on :8787 - it may still be starting." -ForegroundColor Yellow
}

# -- Open browser ----------------------------------------------------------
Write-Host ""
Write-Host "Opening GestureFlow UI: http://127.0.0.1:8787" -ForegroundColor Cyan
Start-Process "http://127.0.0.1:8787"

Write-Host ""
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  GAZE  : look at screen to move cursor (auto jump)"        -ForegroundColor White
Write-Host "  HAND  : move fingers for precision control"                -ForegroundColor White
Write-Host "  WINK  right -> left click  |  WINK left -> right click"     -ForegroundColor White
Write-Host "  PINCH : click  |  FIST : pause  |  R : recalibrate"       -ForegroundColor White
Write-Host "  Q or Ctrl+C in AI window to stop"                          -ForegroundColor White
Write-Host "============================================================" -ForegroundColor Cyan
