#!/bin/bash
# Installs Perch as a per-user launchd agent: starts at login, restarts on crash.
# Run `python -m perch auth` first; the daemon cannot open a browser.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
PYTHON="$REPO/.venv/bin/python"
LOGS="$HOME/Library/Logs/Perch"
LABEL="com.perch.daemon"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

mkdir -p "$LOGS" "$HOME/Library/LaunchAgents"
sed -e "s|__PYTHON__|$PYTHON|" -e "s|__REPO__|$REPO|" -e "s|__LOGS__|$LOGS|" \
    "$REPO/launchd/$LABEL.plist.template" > "$PLIST"
plutil -lint "$PLIST"

# Reload if already installed.
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Installed. Check with: launchctl print gui/$(id -u)/$LABEL | head -20"
echo "Logs: $LOGS/perch.log"
