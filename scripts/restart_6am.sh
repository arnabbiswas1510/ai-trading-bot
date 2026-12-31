#!/usr/bin/env bash
# scripts/restart_6am.sh
# Scheduled 6:00 AM ET restart for IB Gateway & trading containers.
# Restarts containers, waits 45s for 2FA TOTP login, and runs health verification.
# Fires Telegram success/failure notification automatically.
set -eu

PROJECT_DIR="${PROJECT_DIR:-/home/pom/docker/ai-trading-bot}"
cd "$PROJECT_DIR" || exit 1

LOG_FILE="$PROJECT_DIR/logs/cron_restart.log"
mkdir -p "$PROJECT_DIR/logs"

echo "==========================================" >> "$LOG_FILE"
echo "[$(date)] Starting 6:00 AM Container Restart..." >> "$LOG_FILE"

# The shared lifecycle holds maintenance through restart AND its health check.
# The morning restart explicitly reconnects IBKR after a temporary disconnect.
# It does not change the dashboard's persisted entry permission.
sh scripts/deploy_runtime.sh --restart >> "$LOG_FILE" 2>&1

echo "[$(date)] Morning reconnect completed; saved trading permission preserved." >> "$LOG_FILE"
