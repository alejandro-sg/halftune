#!/bin/sh
# Builds "build/Halftune.app". Needs only Apple's Command Line Tools (xcode-select --install).
set -eu
cd "$(dirname "$0")/.."
app="build/Halftune.app"
rm -rf "$app" build/icon.iconset
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources/weekly_discovery" build/icon.iconset
swiftc -O -swift-version 5 -target "$(uname -m)-apple-macosx14.0" mac/main.swift -o "$app/Contents/MacOS/Halftune"
swift mac/icon.swift mac/logo.svg build/icon.png
for size in 16 32 128 256 512; do
  sips -z $size $size build/icon.png --out "build/icon.iconset/icon_${size}x$size.png" >/dev/null
  sips -z $((size * 2)) $((size * 2)) build/icon.png --out "build/icon.iconset/icon_${size}x$size@2x.png" >/dev/null
done
iconutil -c icns build/icon.iconset -o "$app/Contents/Resources/AppIcon.icns"
cp weekly_discovery/*.py weekly_discovery/app.html "$app/Contents/Resources/weekly_discovery/"
cat > "$app/Contents/Info.plist" <<'P'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>io.github.alejandro-sg.halftune</string>
  <key>CFBundleName</key><string>Halftune</string>
  <key>CFBundleExecutable</key><string>Halftune</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>0.1.0</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>LSUIElement</key><true/>
  <key>NSAppleEventsUsageDescription</key>
  <string>Halftune reads what you play in Music to find new songs, and creates playlists from songs you keep.</string>
  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict></plist>
P
codesign --force --sign - "$app"
echo "Built $app"
