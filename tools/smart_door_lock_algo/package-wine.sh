#!/usr/bin/env bash
set -euo pipefail

tool_dir="$(cd "$(dirname "$0")" && pwd)"
cd "$tool_dir/../.."
tool=tools/smart_door_lock_algo
assets=tools/face_detect/cup2_gui/assets
name=Smart-Door-Lock-Workbench
qt_version=6.7.3

wine_bin="${WINE_BIN:-wine}"
if [[ -z ${WINE_BIN:-} ]] && ! command -v wine >/dev/null; then
    wine_bin='/Applications/Wine Staging.app/Contents/Resources/wine/bin/wine'
fi
if ! command -v "$wine_bin" >/dev/null; then
    echo '请安装 Wine Staging，或通过 WINE_BIN 指定 wine 可执行文件。' >&2
    exit 1
fi
"$wine_bin" --version
export WINEPREFIX="${WINEPREFIX:-$HOME/.wine-smart-door-lock-package}"
export WINEARCH=win64

mkdir -p "$tool/.pyinstaller" "$tool/dist"
stage="$(mktemp -d "$tool/.pyinstaller/wine.XXXXXX")"
trap 'rm -rf -- "$stage"' EXIT

venv='C:\sdl-qt673'
python_exe="$venv\Scripts\python.exe"
if [[ ! -f "$WINEPREFIX/drive_c/sdl-qt673/Scripts/python.exe" ]]; then
    # Use a fixed Windows path so bootstrap also works with non-ASCII user names.
    base_python='C:\sdl-python312\python.exe'
    if [[ ! -f "$WINEPREFIX/drive_c/sdl-python312/python.exe" ]]; then
        installer="$stage/python-3.12.10-amd64.exe"
        curl -fL --retry 3 -o "$installer" \
            https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe
        echo "67b5635e80ea51072b87941312d00ec8927c4db9ba18938f7ad2d27b328b95fb  $installer" | shasum -a 256 -c -
        "$wine_bin" "$installer" /quiet InstallAllUsers=0 'TargetDir=C:\sdl-python312' \
            Include_launcher=0 Include_test=0 Include_pip=1
    fi
    "$wine_bin" "$base_python" -m venv "$venv"
fi

"$wine_bin" "$python_exe" -c 'import sys, struct; assert sys.version_info[:3] == (3,12,10) and struct.calcsize("P") == 8, "Expected Windows Python 3.12.10 x64"'
if ! "$wine_bin" "$python_exe" -m pip --version >/dev/null 2>&1; then
    echo '正在恢复 Wine 虚拟环境中的 pip…'
    "$wine_bin" "$python_exe" -m ensurepip --upgrade
fi
"$wine_bin" "$python_exe" -m pip install --disable-pip-version-check --timeout 180 \
    -r "$tool/requirements.txt" "PySide6==$qt_version" 'PyInstaller==6.22.3' \
    'pyinstaller-hooks-contrib==2026.10' 'Pillow==13.0.0' 'pyserial==3.5'
"$wine_bin" "$python_exe" -c 'from PySide6 import QtCore, QtWidgets, QtMultimedia; print("Qt", QtCore.qVersion())'

# PyInstaller resolves asset sources relative to its generated spec file.
# Wine's default Z: drive maps to the host filesystem root.
"$wine_bin" "$python_exe" -m PyInstaller --windowed --onedir --name "$name" \
    --paths "Z:$PWD" --distpath "$stage/dist" --workpath "$stage/work" --specpath "$stage" \
    --add-data "Z:$PWD/$assets;$assets" "$tool/launcher.py"

bundle="$stage/dist/$name"
for required in "$name.exe" _internal/PySide6/Qt6Core.dll \
    _internal/PySide6/plugins/platforms/qwindows.dll \
    _internal/PySide6/plugins/multimedia/ffmpegmediaplugin.dll \
    "_internal/$assets/tts/manifest.json"; do
    [[ -s "$bundle/$required" ]] || { echo "打包缺少 $required" >&2; exit 1; }
done

archive="$tool_dir/dist/$name-win64-wine-Qt$qt_version.zip"
(cd "$stage/dist" && zip -qr ../package.zip "$name")
unzip -tq "$stage/package.zip"
mv -f "$stage/package.zip" "$archive"
echo "Windows x64 打包完成：$archive"
