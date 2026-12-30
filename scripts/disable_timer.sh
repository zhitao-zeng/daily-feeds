#!/usr/bin/env bash
set -euo pipefail

systemctl --user disable --now zhitao-daily-feeds.timer 2>/dev/null || true
systemctl --user stop zhitao-daily-feeds.service 2>/dev/null || true
echo "Disabled and stopped zhitao-daily-feeds.timer."
echo "Re-enable later with: systemctl --user enable --now zhitao-daily-feeds.timer"
