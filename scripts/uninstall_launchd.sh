#!/bin/bash
# Stops the Perch agent and removes it from launchd.
set -euo pipefail
LABEL="com.perch.daemon"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/$LABEL.plist"
echo "Uninstalled."
