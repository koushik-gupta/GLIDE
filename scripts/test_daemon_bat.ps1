$proc = Start-Process -FilePath ".\scripts\launch_daemon.bat" -PassThru -WindowStyle Normal
Start-Sleep -Seconds 4
$exited = $proc.HasExited
Write-Host "HasExited: $exited"
if (-not $exited) {
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:8787/api/status" -UseBasicParsing
        Write-Host "HTTP Status: $($r.StatusCode)"
        Write-Host "Response: $($r.Content)"
    } catch {
        Write-Host "HTTP failed: $_"
    }
    $proc.Kill()
} else {
    Write-Host "Daemon exited early - it crashed!"
}
