#!/usr/bin/env bash
# Commit data/ + docs/data and push to main, surviving races with other writers
# (the news routine pushes data/news.json; a manual run may push too).
#   scripts/commit_push.sh "<commit message>"
# Exit 0 when pushed or nothing to commit; exit 1 only if every attempt failed
# (a persistent problem such as missing permissions, not a race).
set -uo pipefail
msg="$1"
ATTEMPTS=6

git config user.name "trading-bot"
git config user.email "trading-bot@users.noreply.github.com"
git add -A data docs/data
if git diff --cached --quiet; then
  echo "No changes to commit"
  exit 0
fi
git commit -q -m "$msg"

for i in $(seq 1 $ATTEMPTS); do
  if git push -q origin HEAD:main; then
    echo "Pushed on attempt $i"
    exit 0
  fi
  echo "Push rejected (attempt $i/$ATTEMPTS) – integrating remote changes"
  sleep $(( i * 3 + RANDOM % 5 ))
  git fetch -q origin main || continue
  # During a rebase "theirs" is the commit being replayed, i.e. this run's files win on conflict.
  if ! git rebase -q -X theirs origin/main; then
    git rebase --abort 2>/dev/null
    # Fallback: put this run's data on top of the remote, but keep the remote's news.json
    # (owned by the news routine), and recommit.
    tmp=$(mktemp -d)
    cp -R data "$tmp/data"; mkdir -p "$tmp/docs"; cp -R docs/data "$tmp/docs/data" 2>/dev/null
    git reset -q --hard origin/main
    rm -rf data docs/data
    cp -R "$tmp/data" data; mkdir -p docs; cp -R "$tmp/docs/data" docs/data 2>/dev/null
    git checkout origin/main -- data/news.json 2>/dev/null || true
    git add -A data docs/data
    git diff --cached --quiet || git commit -q -m "$msg"
  fi
done
echo "::error::Could not push the bot state after $ATTEMPTS attempts"
exit 1
