#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
venv_dir="${SMART_DOOR_LOCK_VENV:-$script_dir/.venv}"
python_bin="${PYTHON_BIN:-python3}"
venv_python="$venv_dir/bin/python"

if [[ ! -x "$venv_python" ]]; then
    if ! command -v "$python_bin" >/dev/null 2>&1; then
        printf 'Python was not found on PATH: %s\n' "$python_bin" >&2
        printf 'Install Python 3.10 or newer, or set PYTHON_BIN to a Python executable.\n' >&2
        exit 1
    fi
    printf 'Creating virtual environment: %s\n' "$venv_dir"
    "$python_bin" -m venv "$venv_dir"
fi

if ! "$venv_python" -m pip --version >/dev/null 2>&1; then
    printf 'Restoring pip in the virtual environment...\n'
    "$venv_python" -m ensurepip --upgrade
fi

printf 'Installing or updating dependencies...\n'
"$venv_python" -m pip install --disable-pip-version-check \
    -r "$script_dir/../face_detect/cup2_gui/requirements.txt"

exec "$venv_python" "$script_dir/launcher.py" "$@"
