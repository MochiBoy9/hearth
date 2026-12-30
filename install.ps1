# Installs Hearth for the current user: program folder, Start menu and desktop shortcuts, entry in Installed apps.
$ErrorActionPreference = "Stop"
$from = $PSScriptRoot; $to = Join-Path $env:LOCALAPPDATA "Programs\Hearth"
if (-not (Test-Path "$from\Hearth.exe")) { throw "Run this from the folder that holds Hearth.exe." }
if (Get-Process Hearth -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq "$to\Hearth.exe" }) { throw "Close Hearth first, then run this again." }
robocopy $from $to /MIR /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { throw "Copying the files failed." }
Get-ChildItem $to -Recurse -File | Unblock-File  # Windows refuses to load some files that came from the internet
$shell = New-Object -ComObject WScript.Shell
foreach ($dir in [Environment]::GetFolderPath("Programs"), [Environment]::GetFolderPath("Desktop")) {
    $s = $shell.CreateShortcut((Join-Path $dir "Hearth.lnk")); $s.TargetPath = "$to\Hearth.exe"; $s.WorkingDirectory = $to
    $s.Description = "Coding agent for local models"; $s.Save()
}
$key = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Hearth"
New-Item $key -Force | Out-Null
$values = @{ DisplayName = "Hearth"; DisplayVersion = (Get-Content "$to\version.txt" -TotalCount 1); DisplayIcon = "$to\Hearth.exe"; InstallLocation = $to; Publisher = "Hearth"
    UninstallString = "powershell -NoProfile -ExecutionPolicy Bypass -File `"$to\uninstall.ps1`"" }
foreach ($k in $values.Keys) { Set-ItemProperty $key $k $values[$k] }
Set-ItemProperty $key NoModify 1 -Type DWord; Set-ItemProperty $key NoRepair 1 -Type DWord
"Installed to $to"
