$root = Split-Path -Parent $PSScriptRoot
$daemonExe = Join-Path $root "daemon\target\debug\gestureflow_daemon.exe"
$outFile = Join-Path $root "daemon_out.txt"
$errFile = Join-Path $root "daemon_err.txt"

$p = Start-Process -FilePath $daemonExe `
    -RedirectStandardOutput $outFile `
    -RedirectStandardError $errFile `
    -PassThru `
    -WindowStyle Hidden `
    -WorkingDirectory $root

Write-Host "Daemon PID: $($p.Id)"
Start-Sleep -Seconds 3

Write-Host "HasExited: $($p.HasExited)"
Write-Host "--- STDOUT ---"
if (Test-Path $outFile) { Get-Content $outFile }
Write-Host "--- STDERR ---"
if (Test-Path $errFile) { Get-Content $errFile }

if (-not $p.HasExited) {
    Write-Host "Daemon still running, killing..."
    $p.Kill()
}
