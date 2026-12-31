$ErrorActionPreference = "Stop"

$packageRoot = $PSScriptRoot
$repoRoot = Split-Path -Parent (Split-Path -Parent $packageRoot)
$assetsRoot = Join-Path $repoRoot "tools\face_detect\cup2_gui\assets"
$workRoot = Join-Path $packageRoot ".pyinstaller"
$distRoot = Join-Path $packageRoot "dist"
$launcher = Join-Path $packageRoot "launcher.py"
$requirementsFile = Join-Path $packageRoot "requirements.txt"

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    throw "Python was not found on PATH. Install Python 3.10+ and run this script again."
}

if (-not (Test-Path -LiteralPath $launcher)) {
    throw "Packaging entry point was not found: $launcher"
}

if (-not (Test-Path -LiteralPath $assetsRoot)) {
    throw "Shared GUI assets were not found: $assetsRoot"
}

python -c "import PyInstaller" 2>$null
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller is not installed for this Python. Run: python -m pip install -r `"$requirementsFile`""
}

python -m PyInstaller `
    --noconfirm `
    --clean `
    --windowed `
    --onedir `
    --name "Smart-Door-Lock-Workbench" `
    --paths $repoRoot `
    --distpath $distRoot `
    --workpath $workRoot `
    --specpath $workRoot `
    --add-data "$assetsRoot;tools\face_detect\cup2_gui\assets" `
    --collect-all PySide6.QtMultimedia `
    $launcher

if ($LASTEXITCODE -ne 0) { throw "GUI packaging failed: $LASTEXITCODE" }
Write-Host "Package created: $(Join-Path $distRoot 'Smart-Door-Lock-Workbench\Smart-Door-Lock-Workbench.exe')"
