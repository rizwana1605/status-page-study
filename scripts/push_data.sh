#!/usr/bin/env bash
# Commit everything in ./data-branch and push it, retrying after a rebase if another run pushed first.
set -euo pipefail

DIR="${DATA_DIR:-data-branch}"
BRANCH="${DATA_BRANCH:-data}"

cd "$DIR"
git add -A
if git diff --cached --quiet; then
  echo "nothing to commit"
  exit 0
fi
git commit --quiet -m "data $(date -u +%Y-%m-%dT%H:%M:%SZ)"

for attempt in 1 2 3 4 5; do
  if git push --quiet origin "HEAD:refs/heads/$BRANCH"; then
    echo "pushed"
    exit 0
  fi
  echo "push failed (attempt $attempt), rebasing and retrying"
  git pull --quiet --rebase origin "$BRANCH" || true
  sleep $((attempt * 3))
done
echo "push failed after 5 attempts" >&2
exit 1
