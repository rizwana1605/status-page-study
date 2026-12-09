#!/usr/bin/env bash
# Check out the orphan "data" branch into ./data-branch (creating it locally if it does not exist yet).
# Needs REPO_URL, for example https://x-access-token:TOKEN@github.com/OWNER/REPO.git
set -euo pipefail

: "${REPO_URL:?REPO_URL must be set}"
DIR="${DATA_DIR:-data-branch}"
BRANCH="${DATA_BRANCH:-data}"

rm -rf "$DIR"
if git ls-remote --exit-code --heads "$REPO_URL" "$BRANCH" >/dev/null 2>&1; then
  git clone --quiet --branch "$BRANCH" --single-branch --depth 1 "$REPO_URL" "$DIR"
else
  mkdir -p "$DIR"
  git -C "$DIR" init --quiet -b "$BRANCH"
  git -C "$DIR" remote add origin "$REPO_URL"
fi
git -C "$DIR" config user.name "study-collector"
git -C "$DIR" config user.email "study-collector@users.noreply.github.com"
echo "data branch ready in $DIR"
