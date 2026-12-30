# Removes the Hearth program and its shortcuts. Conversations and settings in the .hearth folder stay.
$to = Join-Path $env:LOCALAPPDATA "Programs\Hearth"
if (Get-Process Hearth -ErrorAction SilentlyContinue) { Write-Host "Close Hearth first."; Start-Sleep 4; exit 1 }
foreach ($dir in [Environment]::GetFolderPath("Programs"), [Environment]::GetFolderPath("Desktop")) {
    Remove-Item -LiteralPath (Join-Path $dir "Hearth.lnk") -ErrorAction SilentlyContinue
}
Remove-Item "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Hearth" -Recurse -ErrorAction SilentlyContinue
Set-Location $env:TEMP
Remove-Item -LiteralPath $to -Recurse -Force
Write-Host "Hearth is removed. Your conversations are still in $env:USERPROFILE\.hearth"; Start-Sleep 3
