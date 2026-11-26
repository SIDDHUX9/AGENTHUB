#!/usr/bin/env bash
# Create an isolated git worktree for an agent and task slug.
# Usage: scripts/worktree.sh <agent> <task-slug>
set -euo pipefail

usage() {
  echo "Usage: $0 <agent> <task-slug>" >&2
  echo "Example: $0 nemotron health-endpoint" >&2
  exit 1
}

if [[ $# -ne 2 ]]; then
  usage
fi

AGENT="$1"
RAW_SLUG="$2"

if [[ -z "$AGENT" || -z "$RAW_SLUG" ]]; then
  usage
fi

# Normalize slug to lowercase alphanumeric + hyphens
SLUG="$(printf '%s' "$RAW_SLUG" | tr '[:upper:]' '[:lower:]' | sed -E 's/[^a-z0-9-]+/-/g; s/^-+//; s/-+$//')"
if [[ -z "$SLUG" ]]; then
  echo "Error: task-slug '$RAW_SLUG' produced an empty slug." >&2
  exit 1
fi

# Resolve main repository root (handles running from main checkout or another worktree)
COMMON_GIT_DIR="$(git rev-parse --git-common-dir)"
MAIN_REPO="$(cd "$COMMON_GIT_DIR/.." && pwd -P)"
WORKTREES_ROOT="$(cd "$MAIN_REPO/.." && pwd -P)/agenthub-worktrees"
WORKTREE_DIR="${WORKTREES_ROOT}/${AGENT}-${SLUG}"
BRANCH_NAME="agent/${AGENT}/${SLUG}"

mkdir -p "$WORKTREES_ROOT"

if [[ -d "$WORKTREE_DIR" ]]; then
  echo "Worktree already exists at: $WORKTREE_DIR"
  exit 0
fi

# Base branch: prefer 'main', fall back to current HEAD if main does not exist yet
BASE_REF="main"
if ! git -C "$MAIN_REPO" show-ref --verify --quiet "refs/heads/main"; then
  BASE_REF="HEAD"
fi

if git -C "$MAIN_REPO" show-ref --verify --quiet "refs/heads/${BRANCH_NAME}"; then
  echo "Attaching existing branch '${BRANCH_NAME}' to worktree..." >&2
  git -C "$MAIN_REPO" worktree add "$WORKTREE_DIR" "$BRANCH_NAME"
else
  git -C "$MAIN_REPO" worktree add -b "$BRANCH_NAME" "$WORKTREE_DIR" "$BASE_REF"
fi

echo "$WORKTREE_DIR"
