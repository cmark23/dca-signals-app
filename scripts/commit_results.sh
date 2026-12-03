#!/usr/bin/env bash
# Commit engine output. If the dashboard pushed in the meantime (settings, transactions,
# to-do status), the user's versions of those files win; to-do lists are merged.
set -euo pipefail
git config user.name "dca-signal-bot"
git config user.email "dca-signal-bot@users.noreply.github.com"
git add "$DATA"
git diff --cached --quiet && { echo "nothing to commit"; exit 0; }
git commit -q -m "signals $(date -u +%F)"
BRANCH=$(git rev-parse --abbrev-ref HEAD)
for attempt in 1 2 3 4; do
  if git push -q origin "HEAD:$BRANCH"; then echo "pushed"; exit 0; fi
  echo "push rejected (attempt $attempt) - merging remote changes"
  git fetch -q origin "$BRANCH"
  cp "$DATA/todo.json" /tmp/todo.ours.json 2>/dev/null || echo "[]" > /tmp/todo.ours.json
  git show "origin/$BRANCH:$DATA/todo.json" > /tmp/todo.theirs.json 2>/dev/null || echo "[]" > /tmp/todo.theirs.json
  git reset -q --soft "origin/$BRANCH"
  for f in settings.json transactions.json push.json; do
    git checkout "origin/$BRANCH" -- "$DATA/$f" 2>/dev/null || true
  done
  python "$ENGINE/engine/merge_todo.py" /tmp/todo.ours.json /tmp/todo.theirs.json > "$DATA/todo.json"
  git add "$DATA"
  git commit -q -m "signals $(date -u +%F) (merged)" || true
  sleep $((attempt * 3))
done
echo "could not push results" >&2
exit 1
