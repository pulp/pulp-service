#!/usr/bin/env bash
# The only way cos-rh lands a change to .buzz/staff/promises.md.
#
# After the 2026-12-04 incident: a promise branch was cut from a main tip that
# predated a deletion that merged minutes later, the session read its stale
# local clone and reported a resurrection that never reached main, and the
# open PR still carried the closed line in its head file. So every promises.md
# edit starts from a fresh fetch of main, and the push refuses when the branch
# base is behind main (after one three-way rebase) or when the diff would
# re-add a promise line from main's history.
#
# Usage:
#   promise-edit.sh start <branch>            fetch, branch from origin/main
#   promise-edit.sh push <branch> [--allow-reopen] [--force]
#       re-fetch, rebase once if behind, refuse a still-stale base, refuse a
#       resurrected line (a deliberate reopen needs --allow-reopen), then push.
#       --force replaces the remote branch (force-with-lease): only for
#       rebuilding an open PR's branch on fresh main, never on main itself.
set -euo pipefail

REPO="${REPO:-/state/repos/hosted-agents}"
FILE=".buzz/staff/promises.md"
cd "$REPO"

cmd="${1:-}"; shift || true
case "$cmd" in
start)
  branch="$1"
  git fetch origin main
  git checkout -B "$branch" origin/main
  echo "ok: $branch cut from origin/main $(git rev-parse --short origin/main)"
  ;;
push)
  branch="$1"
  force=""; allow_reopen=""
  for a in "$@"; do
    [ "$a" = "--force" ] && force="--force-with-lease"
    [ "$a" = "--allow-reopen" ] && allow_reopen=1
  done
  git fetch origin main
  git checkout "$branch"
  # One three-way rebase when the base is behind; a conflict is a refusal.
  if [ "$(git merge-base HEAD origin/main)" != "$(git rev-parse origin/main)" ]; then
    if ! git rebase origin/main; then
      git rebase --abort
      echo "REFUSED: rebasing $branch onto fresh main conflicted; rebuild the change on origin/main by hand." >&2
      exit 1
    fi
  fi
  if [ "$(git merge-base HEAD origin/main)" != "$(git rev-parse origin/main)" ]; then
    echo "REFUSED: $branch base is behind origin/main even after a rebase; resolve by hand." >&2
    exit 1
  fi
  # A promises edit touches only promises.md.
  other="$(git diff --name-only origin/main HEAD | grep -v "^${FILE}$" || true)"
  if [ -n "$other" ]; then
    echo "REFUSED: $branch also touches: $other" >&2
    exit 1
  fi
  # No closed line may come back: each added owner line must be new to main's
  # history, not a line main once carried and deleted.
  readded=0
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    # Not "git log | grep -q": with pipefail, grep -q closing the pipe early
    # SIGPIPEs git log and inverts the answer.
    hits="$(git log origin/main --format=%H -S"$line" -- "$FILE")"
    if [ -n "$hits" ]; then
      if [ "$allow_reopen" = 1 ]; then
        echo "note: re-adding a line from main's history (--allow-reopen): $line"
      else
        echo "REFUSED: this line existed on main before, likely a closed promise:" >&2
        echo "  $line" >&2
        echo "reopen it deliberately with --allow-reopen." >&2
        readded=1
      fi
    fi
  done < <(git diff origin/main HEAD -- "$FILE" | sed -n 's/^+\(- owner: .*\)$/\1/p')
  [ "$readded" = 0 ] || exit 1
  git push $force -u origin "$branch"
  echo "ok: pushed $branch at $(git rev-parse --short HEAD), base $(git rev-parse --short origin/main)"
  ;;
*)
  echo "usage: promise-edit.sh start <branch> | push <branch> [--allow-reopen] [--force]" >&2
  exit 1
  ;;
esac
