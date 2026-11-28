#!/bin/bash
# Build the single-file Linux binary and Vita-Remote-<ver>-Linux-x86_64.tar.gz into release-out/.
# Usage: packaging/build-linux.sh [version]   (build on the oldest glibc you want to support, e.g. Ubuntu 22.04)
set -euo pipefail
cd "$(dirname "$0")/.."
VER=${1:-${VR_VERSION:-2.1.0}}; VER=${VER#v}
OUT=release-out
PYI=$(command -v pyinstaller || true)
if [ -z "$PYI" ]; then
  python3 -m venv "$OUT/.venv" && "$OUT/.venv/bin/pip" install -q "pyinstaller>=6,<7"
  PYI="$OUT/.venv/bin/pyinstaller"
fi
VR_VERSION=$VER "$PYI" --noconfirm --clean --distpath "$OUT/app" --workpath "$OUT/build" packaging/vita-remote.spec
BIN="$OUT/app/vita-remote-linux-x86_64"
chmod +x "$BIN"
"$BIN" selftest                                          # frozen smoke test
TGZ="$OUT/Vita-Remote-$VER-Linux-x86_64.tar.gz"
tar -czf "$TGZ" -C "$OUT/app" vita-remote-linux-x86_64 -C "$PWD" LICENSE THIRD_PARTY_NOTICES.md
echo "built: $TGZ ($(du -h "$TGZ" | cut -f1))"
