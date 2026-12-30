#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STATE_DIR="${FEEDS_STATE_DIR:-$HOME/.local/state/zhitao-daily-feeds}"
LOCK_FILE="$STATE_DIR/run.lock"
LOG_FILE="$STATE_DIR/run.log"
PROXY="${FEEDS_PROXY:-http://127.0.0.1:17891}"
PYTHON_BIN="${FEEDS_PYTHON:-/usr/bin/python3}"

mkdir -p "$STATE_DIR"

exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  echo "$(date -Iseconds) [INFO] Another daily-feeds run holds lock; skipping." >> "$LOG_FILE"
  exit 0
fi

export FEEDS_PROXY="$PROXY"
export FEEDS_STATE_DIR="$STATE_DIR"
export HTTP_PROXY="$PROXY"
export HTTPS_PROXY="$PROXY"
export NO_PROXY="127.0.0.1,localhost"

cd "$REPO_DIR"
echo "$(date -Iseconds) [INFO] Starting daily-feeds run (proxy=$PROXY)" >> "$LOG_FILE"

"$PYTHON_BIN" -m feedgen.pipeline --run-once
"$PYTHON_BIN" -m feedgen.pipeline --check-privacy

if ! git diff --quiet -- docs/ || [ -n "$(git ls-files --others --exclude-standard -- docs/)" ]; then
  git add docs/
  if ! git diff --cached --quiet; then
    TODAY="$(TZ=Asia/Shanghai date +%Y-%m-%d)"
    git commit -m "chore(feeds): update daily curated feeds ($TODAY)" >> "$LOG_FILE" 2>&1
    git -c "http.https://github.com.proxy=$PROXY" push origin main >> "$LOG_FILE" 2>&1
    echo "$(date -Iseconds) [INFO] Committed and pushed docs/ updates." >> "$LOG_FILE"
  fi
else
  echo "$(date -Iseconds) [INFO] No changes in docs/; skipping git commit/push." >> "$LOG_FILE"
fi
