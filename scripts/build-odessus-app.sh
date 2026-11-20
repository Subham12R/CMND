#!/usr/bin/env bash
# Build the native SwiftUI Odessus.app into dist/Odessus.app (ad-hoc signed).
#
# The app only speaks the versioned stdio JSON boundary of the Python control
# plane. Because GUI apps do not inherit the shell environment, the checkout
# path is baked into Info.plist (OdessusRepositoryPath); override at runtime with
# ODESSUS_REPO or ODESSUS_TUI_ADAPTER.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
package="$root/odessus-app"
app="$root/dist/Odessus.app"

cd "$package"
swift build -c release --product OdessusApp
binary="$(swift build -c release --show-bin-path)/OdessusApp"
[ -x "$binary" ] || { echo "build produced no executable at $binary" >&2; exit 1; }

rm -rf "$app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
cp "$binary" "$app/Contents/MacOS/OdessusApp"

cat > "$app/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Odessus</string>
  <key>CFBundleDisplayName</key><string>Odessus</string>
  <key>CFBundleIdentifier</key><string>dev.odessus.app</string>
  <key>CFBundleExecutable</key><string>OdessusApp</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>0.1.0</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>OdessusRepositoryPath</key><string>$root</string>
</dict>
</plist>
PLIST

# Ad-hoc signature: runs locally, proves integrity, claims no developer identity.
codesign --force --sign - "$app"
codesign --verify --strict "$app"
echo "built $app"
