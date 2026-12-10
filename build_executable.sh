#!/usr/bin/env bash
# Build a standalone executable of the queue window: one file, no Python, no
# conda, no tkinter needed on the machine that runs it.
#
#   ./build_executable.sh            # build into dist/
#   HPCQ_BUILD_ENV=myenv ./build...  # use a different build environment
#
# The build environment is created once with conda-forge's Xft build of tk, so
# the bundled Tk renders real fonts rather than X11 core bitmaps.
set -euo pipefail

HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
ENV_NAME="${HPCQ_BUILD_ENV:-hpcq_build}"
NAME="hpc-queue-monitor"

note() { printf '\033[1m==>\033[0m %s\n' "$*" >&2; }

conda_root=$(conda info --base 2>/dev/null || echo "$HOME/miniforge3")
env_py="$conda_root/envs/$ENV_NAME/bin/python3"

if [[ ! -x "$env_py" ]]; then
    note "creating build environment '$ENV_NAME' (python, tk with Xft, pyinstaller)"
    command -v mamba >/dev/null && creator=mamba || creator=conda
    "$creator" create -y -n "$ENV_NAME" -c conda-forge \
        python=3.12 "tk=*=xft_*" pyinstaller
fi
[[ -x "$env_py" ]] || { echo "build environment '$ENV_NAME' has no python" >&2; exit 1; }

note "checking the build environment can render real fonts"
if ! DISPLAY="${DISPLAY:-:0}" "$env_py" -c '
import sys, tkinter as tk, tkinter.font as f
r = tk.Tk(); r.withdraw()
ok = f.Font(root=r, family="DejaVu Sans", size=10).actual("family") == "DejaVu Sans"
r.destroy(); sys.exit(0 if ok else 1)' 2>/dev/null; then
    note "warning: this environment resolves fonts to bitmap fallbacks."
    note "         the binary will look coarse; install tk=*=xft_* in '$ENV_NAME'."
fi

cd -- "$HERE"
note "building $NAME"
"$env_py" -m PyInstaller --noconfirm --clean --onefile \
    --name "$NAME" \
    --paths "$HERE" \
    --add-data "$HERE/icons:icons" \
    --hidden-import config \
    --hidden-import setup_dialog \
    --exclude-module numpy --exclude-module pandas --exclude-module matplotlib \
    queue_monitor.py

note "built: $HERE/dist/$NAME  ($(du -h "$HERE/dist/$NAME" | cut -f1))"
note "it needs nothing else: copy it anywhere, or run ./hpcq install-launcher"
