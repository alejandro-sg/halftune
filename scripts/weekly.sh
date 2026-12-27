#!/usr/bin/env bash
# Builds the list every Monday at 9:00. Usage: scripts/weekly.sh install | uninstall
set -euo pipefail

label=io.github.weekly-discovery
plist="$HOME/Library/LaunchAgents/$label.plist"
repo="$(cd "$(dirname "$0")/.." && pwd)"

remove() {
  launchctl bootout "gui/$UID/$label" 2>/dev/null || true
  rm -f "$plist"
}

case "${1:-}" in
  install)
    remove
    mkdir -p "$(dirname "$plist")"
    plutil -create xml1 "$plist"
    plutil -insert Label -string "$label" "$plist"
    plutil -insert ProgramArguments -array "$plist"
    for argument in "$(command -v python3)" -m weekly_discovery build --notify; do
      plutil -insert ProgramArguments -string "$argument" -append "$plist"
    done
    plutil -insert WorkingDirectory -string "$repo" "$plist"
    plutil -insert StartCalendarInterval -json '{"Weekday":1,"Hour":9,"Minute":0}' "$plist"
    plutil -insert StandardErrorPath -string "$HOME/Library/Logs/weekly-discovery.log" "$plist"
    launchctl bootstrap "gui/$UID" "$plist"
    echo "Installed. The next list is built on Monday at 9:00."
    ;;
  uninstall)
    remove
    echo "Removed."
    ;;
  *)
    echo "Usage: scripts/weekly.sh install | uninstall" >&2
    exit 1
    ;;
esac
