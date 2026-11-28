#!/bin/bash
# LEGACY thin wrapper: the implementation is client/vr_deploy.py (pure python, runs on Windows/Linux/macOS):
#   python3 client/vita_remote.py install-fresh <vita-ip> [--port 1337] [--dist DIR] [--dry-run]
# First-time install over VitaShell FTP (start VitaShell, press SELECT; port 1337, anonymous).
set -eu
exec python3 "$(cd "$(dirname "$0")" && pwd)/../client/vita_remote.py" install-fresh "$@"
