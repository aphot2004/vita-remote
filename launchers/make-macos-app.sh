#!/bin/sh
# Builds dist-app/Vita Remote.app (no compiled code): opens Terminal running the .command in the repo.
set -e
ROOT=$(cd "$(dirname "$0")/.." && pwd)
APP="$ROOT/dist-app/Vita Remote.app"
rm -rf "$APP"; mkdir -p "$APP/Contents/MacOS"
cat > "$APP/Contents/Info.plist" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleName</key><string>Vita Remote</string>
<key>CFBundleIdentifier</key><string>local.vita-remote.launcher</string>
<key>CFBundleExecutable</key><string>launch</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleVersion</key><string>1</string>
<key>LSMinimumSystemVersion</key><string>10.13</string>
</dict></plist>
PL
cat > "$APP/Contents/MacOS/launch" <<SH
#!/bin/sh
# repo path baked in at build time; rebuild if you move the repo
open -a Terminal "$ROOT/launchers/Vita Remote.command"
SH
chmod +x "$APP/Contents/MacOS/launch"
command -v plutil >/dev/null && plutil -lint "$APP/Contents/Info.plist"
echo "built: $APP"
