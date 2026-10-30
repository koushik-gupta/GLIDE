# GestureFlow — Python Environment Setup Script
# Run this script ONCE to create the venv and install all AI layer dependencies.
# Usage: powershell -ExecutionPolicy Bypass -File scripts\setup_python_env.ps1

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

Write-Host ""
Write-Host "======================================================" -ForegroundColor Cyan
Write-Host "  GestureFlow — Python Environment Setup" -ForegroundColor Cyan
Write-Host "======================================================" -ForegroundColor Cyan
Write-Host ""

# ── Check Python ─────────────────────────────────────────────────
Write-Host "[1/4] Checking Python version..." -ForegroundColor Yellow
$python = (Get-Command python -ErrorAction SilentlyContinue)
if (-not $python) {
    Write-Error "Python not found. Please install Python 3.12+ from https://python.org"
    exit 1
}
$version = python --version
Write-Host "      Found: $version" -ForegroundColor Green

# ── Create venv ───────────────────────────────────────────────────
$venvPath = Join-Path $root ".venv"
Write-Host "[2/4] Creating virtual environment at .venv\ ..." -ForegroundColor Yellow
if (Test-Path $venvPath) {
    Write-Host "      .venv already exists — skipping creation." -ForegroundColor Gray
} else {
    python -m venv $venvPath
    Write-Host "      Virtual environment created." -ForegroundColor Green
}

# ── Activate & upgrade pip ─────────────────────────────────────────
$pip = Join-Path $venvPath "Scripts\pip.exe"
Write-Host "[3/4] Upgrading pip..." -ForegroundColor Yellow
& $pip install --upgrade pip --quiet
Write-Host "      pip upgraded." -ForegroundColor Green

# ── Install requirements ──────────────────────────────────────────
$reqFile = Join-Path $root "ai\requirements.txt"
Write-Host "[4/4] Installing Python dependencies from ai\requirements.txt ..." -ForegroundColor Yellow
Write-Host "      This may take a few minutes (downloading MediaPipe ~50MB)..." -ForegroundColor Gray
& $pip install -r $reqFile
Write-Host ""
Write-Host "======================================================" -ForegroundColor Green
Write-Host "  Python environment ready!" -ForegroundColor Green
Write-Host ""
Write-Host "  To activate: .venv\Scripts\activate" -ForegroundColor White
Write-Host "  To run AI:   python ai\src\main.py --show" -ForegroundColor White
Write-Host "======================================================" -ForegroundColor Green
Write-Host ""
