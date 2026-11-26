#!/usr/bin/env bash
# Remove an agent worktree (and optionally delete merged branches).
# Usage:
#   scripts/worktree-clean.sh <agent> <task-slug> [--delete-branch]
#   scripts/worktree-clean.sh --merged
#   scripts/worktree-clean.sh --all
set -euo pipefail

usage() {
  cat >&2 <<'EOF'
Usage:
  scripts/worktree-clean.sh <agent> <task-slug> [--delete-branch]
  scripts/worktree-clean.sh --merged   Remove worktrees whose branches are merged into main
  scripts/worktree-clean.sh --all      Remove all worktrees under ../agenthub-worktrees
EOF
  exit 1
}

COMMON_GIT_DIR="$(git rev-parse --git-common-dir)"
MAIN_REPO="$(cd "$COMMON_GIT_DIR/.." && pwd -P)"
WORKTREES_ROOT="$(cd "$MAIN_REPO/.." && pwd -P)/agenthub-worktrees"

if [[ $# -lt 1 ]]; then
  usage
fi

remove_one() {
  local wt_dir="$1"
  local branch_name="$2"
  local delete_branch="${3:-false}"

  if [[ -d "$wt_dir" ]]; then
    git -C "$MAIN_REPO" worktree remove --force "$wt_dir"
    echo "Removed worktree: $wt_dir"
  else
    echo "Worktree not found (skipping): $wt_dir"
  fi

  if [[ "$delete_branch" == "true" && -n "$branch_name" ]]; then
    if git -C "$MAIN_REPO" show-ref --verify --quiet "refs/heads/${branch_name}"; then
      git -C "$MAIN_REPO" branch -D "$branch_name"
      echo "Deleted branch: $branch_name"
    fi
  fi
}

case "$1" in
  --merged)
    if [[ ! -d "$WORKTREES_ROOT" ]]; then
      echo "No worktrees directory found at $WORKTREES_ROOT"
      exit 0
    fi
    while IFS= read -r branch; do
      branch="${branch#\* }"
      branch="${branch#  }"
      [[ "$branch" == agent/* ]] || continue
      slug_part="${branch#agent/}"
      agent="${slug_part%%/*}"
      slug="${slug_part#*/}"
      wt_dir="${WORKTREES_ROOT}/${agent}-${slug}"
      remove_one "$wt_dir" "$branch" "true"
    done < <(git -C "$MAIN_REPO" branch --merged main)
    git -C "$MAIN_REPO" worktree prune
    ;;
  --all)
    if [[ -d "$WORKTREES_ROOT" ]]; then
      for wt_dir in "$WORKTREES_ROOT"/*; do
        [[ -d "$wt_dir" ]] || continue
        branch="$(git -C "$wt_dir" rev-parse --abbrev-ref HEAD 2>/dev/null || true)"
        remove_one "$wt_dir" "$branch" "false"
      done
    fi
    git -C "$MAIN_REPO" worktree prune
    ;;
  *)
    if [[ $# -lt 2 || $# -gt 3 ]]; then
      usage
    fi
    AGENT="$1"
    SLUG="$(printf '%s' "$2" | tr '[:upper:]' '[:lower:]' | sed -E 's/[^a-z0-9-]+/-/g; s/^-+//; s/-+$//')"
    DELETE_BRANCH="false"
    if [[ "${3:-}" == "--delete-branch" ]]; then
      DELETE_BRANCH="true"
    elif [[ -n "${3:-}" ]]; then
      usage
    fi
    remove_one "${WORKTREES_ROOT}/${AGENT}-${SLUG}" "agent/${AGENT}/${SLUG}" "$DELETE_BRANCH"
    git -C "$MAIN_REPO" worktree prune
    ;;
esac
