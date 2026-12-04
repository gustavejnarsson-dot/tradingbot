#!/bin/zsh
# Backup trigger for the trading cycle, run by launchd on the owner's Mac every 30 min.
# GitHub's own cron can be delayed or dropped; the workflow's due-gate skips the run
# if a cycle already succeeded in the last 25 min, so double triggers are harmless.
dow=$(date +%u)   # 1=Mon … 7=Sun
hour=$(date +%H)  # local time (Europe/Stockholm)
[ "$dow" -ge 6 ] && exit 0
[ "$hour" -lt 8 ] || [ "$hour" -gt 22 ] && exit 0
/opt/homebrew/bin/gh workflow run trade.yml -R gustavejnarsson-dot/tradingbot -f gated=true \
  && echo "$(date '+%F %T') dispatched" || echo "$(date '+%F %T') dispatch failed"
