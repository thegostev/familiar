#!/bin/zsh
# run.sh - start Familiar, but only on the host named in the secrets file.
# The code syncs to other Macs through Obsidian Sync; only one server may run.
set -euo pipefail
ENV_FILE="${FAMILIAR_ENV:-$HOME/.secrets/familiar.env}"
ts() { date '+%Y-%m-%d %H:%M:%S'; }
if [[ ! -r "$ENV_FILE" ]]; then
  echo "$(ts) ERROR no secrets file at $ENV_FILE - run bin/migrate.sh" >&2
  exit 1
fi
want=$(grep -E '^FAMILIAR_HOST=' "$ENV_FILE" | cut -d= -f2- || true)
here=$(scutil --get LocalHostName 2>/dev/null || hostname -s)
if [[ -z "$want" ]]; then
  echo "$(ts) ERROR FAMILIAR_HOST is not set in $ENV_FILE" >&2
  exit 1
fi
if [[ "$here" != "$want" ]]; then
  echo "$(ts) INFO Familiar runs only on $want; this is $here - exit"
  exit 0
fi
# pick a Python 3.11+ (tomllib); macOS /usr/bin/python3 is often 3.9
PY=""
for c in /opt/homebrew/bin/python3 python3.13 python3.12 python3.11 python3; do
  if command -v "$c" >/dev/null && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    PY=$(command -v "$c"); break
  fi
done
if [[ -z "$PY" ]]; then
  echo "$(ts) ERROR no Python 3.11+ found (brew install python@3.13)" >&2
  exit 1
fi
cd "${0:A:h}/.."
echo "$(ts) INFO starting with $PY"
exec /usr/bin/env FAMILIAR_ENV="$ENV_FILE" "$PY" server.py
