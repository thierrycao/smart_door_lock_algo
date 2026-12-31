$ErrorActionPreference = "Stop"

$packageRoot = $PSScriptRoot
$sharedToolsRoot = Split-Path -Parent $packageRoot
$repoRoot = Split-Path -Parent (Split-Path -Parent $sharedToolsRoot)
$launcher = Join-Path $sharedToolsRoot "cup2_gui_launcher.py"
$distRoot = Join-Path $packageRoot "dist"
$workRoot = Join-Path $packageRoot ".pyinstaller"

python -m PyInstaller `
    --noconfirm `
    --clean `
    --windowed `
    --onedir `
    --name "Face-Detect-Workbench" `
    --paths $repoRoot `
    --distpath $distRoot `
    --workpath $workRoot `
    --specpath $workRoot `
    --add-data "$packageRoot\assets;tools\face_detect\cup2_gui\assets" `
    --collect-all PySide6.QtMultimedia `
    $launcher

if ($LASTEXITCODE -ne 0) { throw "GUI packaging failed: $LASTEXITCODE" }

Write-Host "Package created: $(Join-Path $distRoot 'Face-Detect-Workbench\Face-Detect-Workbench.exe')"
