#!/usr/bin/env bash
# Open/update or close the single alert issue with a given title (used by the workflows).
#   scripts/gh_issue.sh open  "<title>" <body-file>   # create, or refresh the open one
#       (an open issue gets its body replaced every time, but a new comment – which sends
#        an email – at most every COMMENT_EVERY_H hours, so an outage doesn't spam the owner)
#   scripts/gh_issue.sh close "<title>" "<comment>"   # close it if open
# Needs GH_TOKEN (GITHUB_TOKEN with issues: write) and GH_REPO. Never fails the job.
set -uo pipefail
action="$1"; title="$2"; arg="${3:-}"
COMMENT_EVERY_H="${COMMENT_EVERY_H:-3}"

num=$(gh issue list --state open --search "\"$title\" in:title" --json number,title \
        --jq "map(select(.title == \"$title\")) | .[0].number // empty" 2>/dev/null)

case "$action" in
  open)
    if [ -n "$num" ]; then
      # time of the last notification: newest comment, else the issue's creation
      updated=$(gh issue view "$num" --json comments,createdAt \
                  --jq '(.comments | last | .createdAt) // .createdAt' 2>/dev/null)
      age_h=$(( ( $(date -u +%s) - $(date -u -d "${updated:-1970-01-01T00:00:00Z}" +%s 2>/dev/null || echo 0) ) / 3600 ))
      gh issue edit "$num" --body-file "$arg" >/dev/null && echo "Updated issue #$num"
      if [ "$age_h" -ge "$COMMENT_EVERY_H" ]; then
        gh issue comment "$num" --body "Fortfarande ett problem ($(date -u +'%Y-%m-%d %H:%M') UTC) – se beskrivningen ovan för senaste logg." >/dev/null \
          && echo "Commented on issue #$num"
      fi
    else
      gh label create bot-alert --color B60205 --description "Automatic alert from the trading bot" \
        >/dev/null 2>&1 || true
      gh issue create --title "$title" --body-file "$arg" --label bot-alert \
        || gh issue create --title "$title" --body-file "$arg"
    fi ;;
  close)
    if [ -n "$num" ]; then
      gh issue close "$num" --comment "$arg" >/dev/null && echo "Closed issue #$num"
    fi ;;
  *) echo "usage: $0 open|close <title> <body-file|comment>" >&2 ;;
esac
exit 0
