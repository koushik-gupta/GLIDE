$content = Get-Content "d:\Final Year Project\GestureFlow\scripts\run_dev.ps1" -Raw
$errors = $null
$tokens = $null
$ast = [System.Management.Automation.Language.Parser]::ParseInput($content, [ref]$tokens, [ref]$errors)
if ($errors.Count -eq 0) {
    Write-Host "Syntax OK - no errors"
} else {
    Write-Host "ERRORS:"
    $errors | ForEach-Object { Write-Host $_.Message }
}
