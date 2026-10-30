# GestureFlow — C++ Build Script
# Configures and builds the C++ core engine using CMake + MSVC.
# Usage: powershell -ExecutionPolicy Bypass -File scripts\build_core.ps1 [-Config Release]

param(
    [string]$Config = "Debug"   # "Debug" or "Release"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

Write-Host ""
Write-Host "======================================================" -ForegroundColor Cyan
Write-Host "  GestureFlow — C++ Core Build ($Config)" -ForegroundColor Cyan
Write-Host "======================================================" -ForegroundColor Cyan
Write-Host ""

# ── Check CMake ───────────────────────────────────────────────────
Write-Host "[1/3] Checking CMake..." -ForegroundColor Yellow
$cmake = Get-Command cmake -ErrorAction SilentlyContinue
if (-not $cmake) {
    Write-Error "CMake not found. Install Visual Studio Build Tools (includes CMake) from:`nhttps://visualstudio.microsoft.com/downloads/#build-tools-for-visual-studio-2022"
    exit 1
}
Write-Host "      $(cmake --version | Select-Object -First 1)" -ForegroundColor Green

# ── Configure ─────────────────────────────────────────────────────
$buildDir = Join-Path $root "build"
Write-Host "[2/3] Configuring with CMake..." -ForegroundColor Yellow
cmake -B $buildDir -S $root `
      -G "Visual Studio 17 2022" `
      -A x64 `
      -DCMAKE_BUILD_TYPE=$Config `
      -DBUILD_TESTING=ON

Write-Host "      Configuration complete." -ForegroundColor Green

# ── Build ──────────────────────────────────────────────────────────
Write-Host "[3/3] Building gestureflow_core ($Config)..." -ForegroundColor Yellow
cmake --build $buildDir --config $Config --parallel

$exePath = Join-Path $buildDir "bin\$Config\gestureflow_core.exe"
if (Test-Path $exePath) {
    Write-Host ""
    Write-Host "======================================================" -ForegroundColor Green
    Write-Host "  Build succeeded!" -ForegroundColor Green
    Write-Host "  Executable: $exePath" -ForegroundColor White
    Write-Host "======================================================" -ForegroundColor Green
} else {
    Write-Error "Build failed - executable not found."
}
Write-Host ""
