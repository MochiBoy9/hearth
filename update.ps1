# Started by Hearth to replace itself with the version in this folder. Puts the old version back if that fails.
param([Parameter(Mandatory)][string]$To, [int]$ProcessId = 0, [int]$Retries = 20, [switch]$NoStart)
$ErrorActionPreference = "Stop"
$from = $PSScriptRoot; $work = Split-Path (Split-Path $from); $old = Join-Path $work "old"
# only Hearth's own files are touched, in case someone keeps other things next to them
$names = @(Get-ChildItem -LiteralPath $from -File | ForEach-Object Name)

function Copy-App($a, $b) {
    robocopy "$a\_internal" "$b\_internal" /MIR /IS /R:$Retries /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "Copying the program files failed." }
    robocopy $a $b $names /IS /R:$Retries /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "Copying Hearth.exe failed." }
}

try {
    if (-not (Test-Path -LiteralPath "$To\Hearth.exe")) { throw "Hearth.exe was not found in $To." }
    if ($ProcessId) { Wait-Process -Id $ProcessId -Timeout 60 -ErrorAction SilentlyContinue }
    if (Get-Process Hearth -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq "$To\Hearth.exe" }) { throw "Hearth did not close." }
    Copy-App $To $old
    try { Copy-App $from $To } catch { $why = $_; try { Copy-App $old $To } catch {}; throw $why }
    $key = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Hearth"
    if ((Get-ItemProperty $key -ErrorAction SilentlyContinue).InstallLocation -eq $To) {
        Set-ItemProperty $key DisplayVersion (Get-Content "$from\version.txt" -TotalCount 1)
    }
} catch {
    Set-Content -LiteralPath (Join-Path $work "failed.txt") "$_" -Encoding UTF8
}
if (-not $NoStart) { Start-Process -FilePath "$To\Hearth.exe" -WorkingDirectory $To }
