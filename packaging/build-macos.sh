#!/bin/bash
# Build "Vita Remote.app" and Vita-Remote-<ver>-macOS.dmg into release-out/ (git-ignored).
# Usage: packaging/build-macos.sh [version]   (needs python3; installs PyInstaller into release-out/.venv if missing)
set -euo pipefail
cd "$(dirname "$0")/.."
VER=${1:-${VR_VERSION:-2.2.0}}; VER=${VER#v}
OUT=release-out
PYI=$(command -v pyinstaller || true)
if [ -z "$PYI" ]; then
  python3 -m venv "$OUT/.venv" && "$OUT/.venv/bin/pip" install -q "pyinstaller>=6,<7"
  PYI="$OUT/.venv/bin/pyinstaller"
fi
VR_VERSION=$VER "$PYI" --noconfirm --clean --distpath "$OUT/app" --workpath "$OUT/build" packaging/vita-remote.spec
APP="$OUT/app/Vita Remote.app"
"$APP/Contents/MacOS/Vita Remote" selftest            # frozen smoke test
STAGE="$OUT/dmg"; rm -rf "$STAGE"; mkdir -p "$STAGE"
cp -R "$APP" "$STAGE/"; ln -s /Applications "$STAGE/Applications"
DMG="$OUT/Vita-Remote-$VER-macOS.dmg"; rm -f "$DMG"
hdiutil create -volname "Vita Remote" -srcfolder "$STAGE" -format UDZO -ov "$DMG" >/dev/null
rm -rf "$STAGE"
hdiutil verify "$DMG" >/dev/null
echo "built: $DMG ($(du -h "$DMG" | cut -f1)); app: $(du -sh "$APP" | cut -f1)"
