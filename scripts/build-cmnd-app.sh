#!/usr/bin/env bash
# Build the native SwiftUI CMND.app into dist/CMND.app (ad-hoc signed).
#
# The app only speaks the versioned stdio JSON boundary of the Python control
# plane. Because GUI apps do not inherit the shell environment, the checkout
# path is baked into Info.plist (CMNDRepositoryPath); override at runtime with
# CMND_REPO or CMND_TUI_ADAPTER.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
package="$root/apps/macos"
app="$root/dist/CMND.app"

cd "$package"
swift build -c release --product CMNDApp
binary="$(swift build -c release --show-bin-path)/CMNDApp"
[ -x "$binary" ] || { echo "build produced no executable at $binary" >&2; exit 1; }

rm -rf "$app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
cp "$binary" "$app/Contents/MacOS/CMNDApp"

cat > "$app/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>CMND</string>
  <key>CFBundleDisplayName</key><string>CMND</string>
  <key>CFBundleIdentifier</key><string>dev.cmnd.app</string>
  <key>CFBundleExecutable</key><string>CMNDApp</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>0.1.0</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>CMNDRepositoryPath</key><string>$root</string>
</dict>
</plist>
PLIST

# Ad-hoc signature: runs locally, proves integrity, claims no developer identity.
codesign --force --sign - "$app"
codesign --verify --strict "$app"
echo "built $app"
