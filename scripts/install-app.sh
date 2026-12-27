#!/bin/sh
# Builds the app, puts it in /Applications and opens it. Your lists and votes are kept.
set -eu
cd "$(dirname "$0")/.."
scripts/build-app.sh
app="/Applications/Halftune.app"
id=io.github.alejandro-sg.halftune
if [ -e "$app" ] && [ "$(defaults read "$app/Contents/Info" CFBundleIdentifier)" != "$id" ]; then
  echo "$app is a different app. Nothing was changed." >&2
  exit 1
fi
osascript -e "if application id \"$id\" is running then tell application id \"$id\" to quit" 2>/dev/null || true
tries=0
while pgrep -f "^$app/Contents/MacOS/" >/dev/null; do
  tries=$((tries + 1))
  if [ $tries -gt 20 ]; then echo "Halftune is still running. Quit it and try again." >&2; exit 1; fi
  sleep 0.5
done
rm -rf "$app"
cp -R "build/Halftune.app" "$app"
# macOS can refuse to open an app that has only just quit, so try once more.
open "$app" 2>/dev/null || { sleep 3; open "$app"; }
echo "Installed. Look for the half-dotted record in the menu bar."
