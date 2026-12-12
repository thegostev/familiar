#!/bin/zsh
# migrate.sh - move Familiar's runtime from ~/Projects/linear-ollama-agent to this folder.
#
# Run on the Mac mini, in Terminal, after you stopped the old server (Ctrl-C).
#   bin/migrate.sh --dry-run     show what would happen, change nothing
#   bin/migrate.sh               do it
#   bin/migrate.sh --github      also create private GitHub repos and push (Heim + familiar)
#   bin/migrate.sh --force       overwrite ~/.secrets/familiar.env if it exists
set -euo pipefail

DRY=0; GITHUB=0; FORCE=0
for a in "$@"; do
  case "$a" in
    --dry-run) DRY=1 ;;
    --github)  GITHUB=1 ;;
    --force)   FORCE=1 ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) echo "unknown option: $a" >&2; exit 2 ;;
  esac
done

HERE="${0:A:h:h}"                                   # .../agents/familiar - linear/familiar
HEIM_ROOT="${HERE:h:h:h}"                            # .../Obsidian/Heim
OLD="$HOME/Projects/linear-ollama-agent"
SECRETS="$HOME/.secrets"
ENV_NEW="$SECRETS/familiar.env"
TOKEN_NEW="$SECRETS/familiar-token.json"
LOGDIR="$HOME/Library/Logs/familiar"
STATE="$HOME/Library/Application Support/familiar"
PLIST="$HOME/Library/LaunchAgents/com.thegostev.familiar.plist"
LABEL="com.thegostev.familiar"

ts()  { date '+%Y-%m-%d %H:%M:%S'; }
say() { echo "$(ts) $*"; }
run() {                                             # run "description" cmd args...
  local d="$1"; shift
  if (( DRY )); then say "DRY  $d"; else say "DO   $d"; "$@"; fi
}

say "Familiar folder: $HERE"
say "Heim root:       $HEIM_ROOT"
(( DRY )) && say "--dry-run: nothing will change"

# 1. old server must be stopped (it rewrites the refresh token while running)
if pgrep -f "linear-ollama-agent/server.py" >/dev/null; then
  say "STOP the old server first (Ctrl-C in its Terminal), then run again."; exit 1
fi
say "OK   old server is not running"
PY_REAL=""
for c in /opt/homebrew/bin/python3 python3.13 python3.12 python3.11 python3; do
  if command -v "$c" >/dev/null && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    PY_REAL=$("$c" -c 'import os, sys; print(os.path.realpath(sys.executable))'); break
  fi
done
[[ -n "$PY_REAL" ]] || { say "STOP no Python 3.11+ found - brew install python@3.13, then run again"; exit 1; }
say "OK   Python for launchd: $PY_REAL"

# 2. secrets out of the vault
run "create $SECRETS (0700)" mkdir -p "$SECRETS"
run "chmod 700 $SECRETS" chmod 700 "$SECRETS"
if [[ -e "$ENV_NEW" && $FORCE -eq 0 ]]; then
  say "SKIP $ENV_NEW exists (use --force to overwrite)"
else
  [[ -r "$OLD/.env" ]] || { say "ERROR no $OLD/.env"; exit 1; }
  run "copy $OLD/.env -> $ENV_NEW" cp -p "$OLD/.env" "$ENV_NEW"
fi
if [[ -r "$OLD/token.json" && ! -e "$TOKEN_NEW" ]]; then
  run "copy token.json -> $TOKEN_NEW" cp -p "$OLD/token.json" "$TOKEN_NEW"
fi
run "chmod 600 secrets" chmod 600 "$ENV_NEW" $( [[ -e "$TOKEN_NEW" ]] && echo "$TOKEN_NEW" )
HOSTNAME_NOW=$(scutil --get LocalHostName)
if ! grep -q '^FAMILIAR_HOST=' "$ENV_NEW" 2>/dev/null; then
  run "add FAMILIAR_HOST=$HOSTNAME_NOW" sh -c "printf '\nFAMILIAR_HOST=%s\n' '$HOSTNAME_NOW' >> '$ENV_NEW'"
else
  say "OK   FAMILIAR_HOST already set"
fi
ALEX_LINEAR_ID="22eb2ac6-7cd0-4129-9e3b-5603a2f5a317"     # Alex Gostev, workspace lage
if ! grep -q '^ALLOWED_ACTOR_IDS=' "$ENV_NEW" 2>/dev/null; then
  run "add ALLOWED_ACTOR_IDS (actor gate on)" sh -c "printf 'ALLOWED_ACTOR_IDS=%s\n' '$ALEX_LINEAR_ID' >> '$ENV_NEW'"
else
  say "OK   ALLOWED_ACTOR_IDS already set"
fi

# 3. state + logs
run "create $LOGDIR" mkdir -p "$LOGDIR"
run "create $STATE" mkdir -p "$STATE"

# 4. launchd
run "create ~/Library/LaunchAgents" mkdir -p "${PLIST:h}"
run "render $PLIST" sh -c "sed -e 's|__PY__|$PY_REAL|' -e 's|__SERVER__|$HERE/server.py|' \
  -e 's|__ENV__|$ENV_NEW|' -e 's|__LOGDIR__|$LOGDIR|' \
  '$HERE/launchd/com.thegostev.familiar.plist.template' > '$PLIST'"
run "unload old job (if any)" sh -c "launchctl bootout gui/$(id -u)/$LABEL 2>/dev/null || true"
run "load $LABEL" launchctl bootstrap "gui/$(id -u)" "$PLIST"

# 5. health
if (( ! DRY )); then
  sleep 4
  PORT=$(grep -E '^PORT=' "$ENV_NEW" | cut -d= -f2- || true); PORT=${PORT:-3000}
  if curl -fsS "http://127.0.0.1:$PORT/" >/dev/null; then
    say "OK   Familiar answers on :$PORT"
  else
    say "FAIL no answer on :$PORT - read $LOGDIR/err.log"
    say "     'Operation not permitted' = macOS privacy. Do this once:"
    say "     1. System Settings > Privacy & Security > Full Disk Access > +"
    say "     2. Cmd-Shift-G, paste: $PY_REAL"
    say "     3. launchctl kickstart -k gui/$(id -u)/$LABEL"
    say "     A brew upgrade of Python changes this path: re-grant, then run migrate.sh again."
  fi
fi

# 6. GitHub (optional)
if (( GITHUB )); then
  gh auth status >/dev/null 2>&1 || { say "ERROR gh is not logged in"; exit 1; }
  if git -C "$HERE" remote get-url origin >/dev/null 2>&1; then
    say "SKIP familiar already has an origin"
  else
    run "create thegostev/familiar (private) + push" \
      gh repo create thegostev/familiar --private --source "$HERE" --remote origin --push
  fi
  if git -C "$HEIM_ROOT" remote get-url origin >/dev/null 2>&1; then
    say "SKIP Heim already has an origin"
  else
    run "create thegostev/heim (private) + push" \
      gh repo create thegostev/heim --private --source "$HEIM_ROOT" --remote origin --push
  fi
fi

say "Done. Old folder $OLD is kept as a backup. Remove it after one good week."
