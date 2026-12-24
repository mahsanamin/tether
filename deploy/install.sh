#!/usr/bin/env bash
# Install tether as durable launchd user agents: the server, an optional shell routine,
# and (when zellij is installed) the terminal connector.
# After this, tether runs 24/7 on its own, independent of any terminal or Claude
# Code session, and survives logout/reboot. Re-run any time to reload new code.
#
# It renders the committed plist TEMPLATES (deploy/*.plist) with real values:
#   __REPO__  this checkout's absolute path
#   __UV__    your uv binary
#   __PATH__  your current PATH (so the routine can find your own commands)
# so nothing personal is hardcoded in the repo.
#
# Usage: bash deploy/install.sh [--with-shell | --ssh-only]
# --ssh-only installs or reloads just the optional SSH manager.
set -euo pipefail

# Repo root = the parent of this script's directory, resolved to an absolute path.
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LA="$HOME/Library/LaunchAgents"
AGENTS=(com.tether.server)
case "$*" in
  --with-shell) AGENTS+=(com.tether.routine) ;;
  --ssh-only) AGENTS=(com.tether.ssh) ;;
  "")
    if [ -f "$LA/com.tether.routine.plist" ]; then
      echo "Existing shell agent left unchanged. See docs/terminal-migration.md before enabling routines." >&2
    fi ;;
  *) echo "Usage: bash deploy/install.sh [--with-shell | --ssh-only]" >&2; exit 2 ;;
esac

# Locate uv; fall back to the common install location.
UV="$(command -v uv || true)"
[ -z "$UV" ] && UV="$HOME/.local/bin/uv"
if [ ! -x "$UV" ]; then
  echo "uv not found (looked on PATH and at $UV). Install uv first: https://docs.astral.sh/uv/" >&2
  exit 1
fi

# PATH the agents run with: uv's dir first, then your current PATH, so any custom
# commands you expose in the chat resolve. launchd otherwise gives a bare PATH.
AGENT_PATH="$(dirname "$UV"):$PATH"

# The terminal connector only makes sense where zellij is installed.
if [ "${1:-}" != --ssh-only ]; then
  if command -v zellij >/dev/null 2>&1; then
    AGENTS+=(com.tether.term)
  else
    echo "zellij not found on PATH: skipping the terminal connector (com.tether.term)."
  fi
fi

mkdir -p "$LA"

# Escape the XML text first, then the sed replacement that inserts it.
plist_value() {
  printf '%s\n' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g' -e 's/[\\&|]/\\&/g'
}

# Render each template into LaunchAgents with the real values filled in.
for a in "${AGENTS[@]}"; do
  sed -e "s|__UV__|$(plist_value "$UV")|g" -e "s|__REPO__|$(plist_value "$REPO")|g" \
    -e "s|__PATH__|$(plist_value "$AGENT_PATH")|g" \
    "$REPO/deploy/$a.plist" > "$LA/$a.plist"
done

# Reload cleanly (unload an older copy first, ignore "not loaded").
for a in "${AGENTS[@]}"; do
  launchctl unload "$LA/$a.plist" 2>/dev/null || true
  launchctl load "$LA/$a.plist"
done

if [ "${1:-}" = --ssh-only ]; then
  echo "SSH manager loaded. Check Machines for Add computer. Log: $REPO/ssh.err.log"
  exit 0
fi

sleep 2
echo "== launchd agents =="
launchctl list | grep -i tether || echo "(none listed yet; check the logs below)"
echo "== health =="
curl -fsS -m 4 http://127.0.0.1:4444/health || echo "(server not answering yet; tail $REPO/tether.err.log)"
echo
echo "logs: $REPO/tether.{out,err}.log, $REPO/routine.{out,err}.log and $REPO/term.{out,err}.log"
