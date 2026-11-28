#!/bin/sh
# Linux: ./launchers/vita-remote.sh  (opens the UI in your browser)
cd "$(dirname "$0")/.." || exit 1
PY=$(command -v python3 || command -v python) || { echo "python3 not found"; exit 1; }
"$PY" client/vr_launch.py --open "$@"
