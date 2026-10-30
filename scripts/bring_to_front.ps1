Add-Type -Name Win32v2 -Namespace WinAPI -MemberDefinition '
[DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
[DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
[DllImport("user32.dll")] public static extern IntPtr FindWindow(string lpClassName, string lpWindowName);
' -ErrorAction SilentlyContinue

$windowName = "GestureFlow Debug"
$hwnd = [WinAPI.Win32v2]::FindWindow([NullString]::Value, $windowName)

Write-Host "Searching for window: '$windowName'"
Write-Host "Handle: $hwnd"

if ($hwnd -ne [IntPtr]::Zero) {
    [WinAPI.Win32v2]::ShowWindow($hwnd, 9) | Out-Null      # SW_RESTORE
    [WinAPI.Win32v2]::SetForegroundWindow($hwnd) | Out-Null
    Write-Host "SUCCESS: Camera window is now in front!" -ForegroundColor Green
} else {
    Write-Host "Window not found. It may still be initialising." -ForegroundColor Yellow
    Write-Host "Check the taskbar for a window named 'GestureFlow Debug'" -ForegroundColor Yellow
}
