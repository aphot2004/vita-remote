#!/bin/bash
# macOS: double-click. Opens the Vita Remote UI in your browser.
cd "$(dirname "$0")/.." || exit 1
PY=$(command -v python3 || command -v python)
[ -n "$PY" ] || { echo "python3 not found (install from python.org or: xcode-select --install)"; read -r -p "Enter to close" _; exit 1; }
"$PY" client/vr_launch.py --open "$@" || { echo; echo "Vita Remote exited with an error."; read -r -p "Enter to close" _; }
