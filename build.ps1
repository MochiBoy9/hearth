# Builds dist\Hearth\Hearth.exe. Needs Python, and an internet connection the first time.
$ErrorActionPreference = "Stop"
$src = $PSScriptRoot; $work = Join-Path $env:TEMP "hearth-build"; $out = Join-Path $src "dist\Hearth"
$py = Join-Path $work "venv\Scripts\python.exe"
if (-not (Test-Path $py)) { python -m venv (Join-Path $work "venv"); & $py -m pip install -q -r "$src\requirements.txt" pyinstaller }
& $py -m PyInstaller --noconfirm --clean --windowed --name Hearth --icon "$src\hearth.ico" --add-data "$src\ui;ui" --add-data "$src\catalog.json;." `
    --hidden-import desktop --distpath "$work\dist" --workpath "$work\build" --specpath "$work" --log-level WARN "$src\hearth.py"
if ($LASTEXITCODE) { throw "The build failed." }
robocopy "$work\dist\Hearth" $out /MIR /NFL /NDL /NJH /NJS /NP | Out-Null
Copy-Item "$src\install.ps1", "$src\uninstall.ps1" $out
"Built $out\Hearth.exe"
