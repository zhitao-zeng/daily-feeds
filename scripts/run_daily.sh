#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STATE_DIR="${FEEDS_STATE_DIR:-$HOME/.local/state/zhitao-daily-feeds}"
LOCK_FILE="$STATE_DIR/run.lock"
LOG_FILE="$STATE_DIR/run.log"
ALERT_ENV_FILE="${FEEDS_ALERT_ENV:-$HOME/.config/zhitao-daily-feeds/alert.env}"
PROXY="${FEEDS_PROXY:-http://127.0.0.1:17891}"
PYTHON_BIN="${FEEDS_PYTHON:-/usr/bin/python3}"

mkdir -p "$STATE_DIR"

# Write a log line once even when systemd redirects stdout directly to $LOG_FILE.
log_msg() {
  local line="$1"
  if [ -e "$LOG_FILE" ] && [ "$LOG_FILE" -ef /dev/stdout ]; then
    echo "$line"
  else
    echo "$line" | tee -a "$LOG_FILE"
  fi
}

STAGE="init"
ALERT_SENT=0

send_failure_alert() {
  local reason="$1"
  local rc="$2"
  local failed_stage="$3"

  if [ "$ALERT_SENT" -eq 1 ]; then
    return 0
  fi
  ALERT_SENT=1

  if [ ! -f "$ALERT_ENV_FILE" ]; then
    log_msg "$(date -Iseconds) [WARN] Alert config not found ($ALERT_ENV_FILE); skipping Feishu alert."
    return 0
  fi

  local FEISHU_ALERT_USER_ID=""
  local FEISHU_ALERT_IDENTITY="bot"
  local FEISHU_ALERT_PROXY="$PROXY"
  local FEISHU_ALERT_PROFILE=""
  # shellcheck source=/dev/null
  source "$ALERT_ENV_FILE" || return 0

  if [ -z "${FEISHU_ALERT_USER_ID:-}" ]; then
    log_msg "$(date -Iseconds) [WARN] FEISHU_ALERT_USER_ID is empty in alert config; skipping Feishu alert."
    return 0
  fi

  local lark_bin=""
  lark_bin="$(command -v lark-cli || true)"
  if [ -z "$lark_bin" ] && [ -x "$HOME/.local/bin/lark-cli" ]; then
    lark_bin="$HOME/.local/bin/lark-cli"
  fi
  if [ -z "$lark_bin" ]; then
    log_msg "$(date -Iseconds) [WARN] lark-cli not found; skipping Feishu alert."
    return 0
  fi

  local tail_lines=""
  if [ -f "$LOG_FILE" ]; then
    tail_lines="$(grep -v '^[[:space:]]*$' "$LOG_FILE" | tail -n 5 || true)"
  fi
  local now_cst=""
  now_cst="$(TZ=Asia/Shanghai date '+%Y-%m-%d %H:%M:%S CST')"
  local msg=""
  msg="【每日精选 RSS 告警】任务执行失败
时间：${now_cst}
阶段：${failed_stage}
原因：${reason} (exit=${rc})
最近 5 行日志：
${tail_lines}"

  local -a cmd=("$lark_bin" im +messages-send --as "${FEISHU_ALERT_IDENTITY:-bot}")
  if [ -n "${FEISHU_ALERT_PROFILE:-}" ]; then
    cmd+=(--profile "$FEISHU_ALERT_PROFILE")
  fi
  cmd+=(--user-id "$FEISHU_ALERT_USER_ID" --text "$msg")

  if HTTP_PROXY="${FEISHU_ALERT_PROXY:-$PROXY}" \
     HTTPS_PROXY="${FEISHU_ALERT_PROXY:-$PROXY}" \
     LARK_CLI_NO_PROXY_WARN=1 \
     timeout 20 "${cmd[@]}" >/dev/null 2>&1; then
    log_msg "$(date -Iseconds) [INFO] Sent Feishu failure alert (stage=$failed_stage, exit=$rc)."
  else
    log_msg "$(date -Iseconds) [WARN] Failed to send Feishu failure alert (exit code preserved)."
  fi
}

on_term() {
  local sig="$1"
  log_msg "$(date -Iseconds) [ERROR] Received $sig during stage=$STAGE."
  send_failure_alert "$sig" 143 "$STAGE" || true
  exit 143
}

on_exit() {
  local rc=$?
  if [ "$rc" -ne 0 ] && [ "$ALERT_SENT" -eq 0 ]; then
    log_msg "$(date -Iseconds) [ERROR] daily-feeds failed during stage=$STAGE (exit=$rc)."
    send_failure_alert "command error" "$rc" "$STAGE" || true
  fi
  exit "$rc"
}

exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  log_msg "$(date -Iseconds) [INFO] Another daily-feeds run holds lock; skipping."
  exit 0
fi

trap 'on_term SIGTERM' TERM
trap 'on_term SIGINT' INT
trap 'on_exit' EXIT

export FEEDS_PROXY="$PROXY"
export FEEDS_STATE_DIR="$STATE_DIR"
export HTTP_PROXY="$PROXY"
export HTTPS_PROXY="$PROXY"
export NO_PROXY="127.0.0.1,localhost"

cd "$REPO_DIR"
log_msg "$(date -Iseconds) [INFO] Starting daily-feeds run (proxy=$PROXY)"

STAGE="pipeline"
"$PYTHON_BIN" -m feedgen.pipeline --run-once

STAGE="privacy-check"
"$PYTHON_BIN" -m feedgen.pipeline --check-privacy

if ! git diff --quiet -- docs/ || [ -n "$(git ls-files --others --exclude-standard -- docs/)" ]; then
  STAGE="git-commit"
  git add docs/
  if ! git diff --cached --quiet; then
    TODAY="$(TZ=Asia/Shanghai date +%Y-%m-%d)"
    if [ -e "$LOG_FILE" ] && [ "$LOG_FILE" -ef /dev/stdout ]; then
      git commit -m "chore(feeds): update daily curated feeds ($TODAY)"
      STAGE="git-push"
      git -c "http.https://github.com.proxy=$PROXY" push origin main
    else
      git commit -m "chore(feeds): update daily curated feeds ($TODAY)" >> "$LOG_FILE" 2>&1
      STAGE="git-push"
      git -c "http.https://github.com.proxy=$PROXY" push origin main >> "$LOG_FILE" 2>&1
    fi
    log_msg "$(date -Iseconds) [INFO] Committed and pushed docs/ updates."
  fi
else
  log_msg "$(date -Iseconds) [INFO] No changes in docs/; skipping git commit/push."
fi

STAGE="done"
log_msg "$(date -Iseconds) [INFO] Completed daily-feeds run."
