#!/bin/sh
# Double-click in Finder to open this week's songs.
cd "$(dirname "$0")" && exec python3 -m weekly_discovery
