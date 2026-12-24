#!/usr/bin/env bash
# Remove the Tether launchd user agents, or just the optional SSH manager.
# Usage: bash deploy/uninstall.sh [--ssh-only]
set -euo pipefail

LA="$HOME/Library/LaunchAgents"
case "$*" in
  --ssh-only) AGENTS=(com.tether.ssh) ;;
  "") AGENTS=(com.tether.server com.tether.routine com.tether.term com.tether.ssh) ;;
  *) echo "Usage: bash deploy/uninstall.sh [--ssh-only]" >&2; exit 2 ;;
esac
for a in "${AGENTS[@]}"; do
  launchctl unload "$LA/$a.plist" 2>/dev/null || true
  rm -f "$LA/$a.plist"
done
echo "Removed ${AGENTS[*]}. Saved SSH pairings are unchanged."
