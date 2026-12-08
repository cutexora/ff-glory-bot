#!/usr/bin/env bash
# Commit and push only the encrypted state snapshot.
set -euo pipefail

if [ ! -f state.enc ]; then
  exit 0
fi

git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git add state.enc
if git diff --cached --quiet; then
  exit 0
fi

git commit -m "Update encrypted Glory state"
for attempt in 1 2 3; do
  if git push origin HEAD:main; then
    echo "State pushed."
    exit 0
  fi
  git pull --rebase origin main || true
  sleep 2
done
echo "State push failed after retries." >&2
exit 1
