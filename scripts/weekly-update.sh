#!/bin/sh
# Weekly AnkerDeck refresh runner designed for macOS launchd.
#
# Runs on boot (RunAtLoad) and hourly (StartInterval) via LaunchAgent, exiting
# immediately until 7 days have passed since the last successful run. That
# guarantees missed weekly runs catch up on the next boot after shutdown or sleep.
set -eu

export PATH="/Users/rishav/.bun/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:${PATH:-}"

INTERVAL_SECONDS=604800 # 7 days
NEON_PROJECT_ID="${NEON_PROJECT_ID:-polished-tooth-21688313}"
STATE_DIR="${ANKERDECK_STATE_DIR:-$HOME/Library/Application Support/ankerdeck}"
STAMP_FILE="$STATE_DIR/last-run"
LOCK_DIR="$STATE_DIR/update.lock"

FORCE=0
DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --force) FORCE=1 ;;
    --dry-run) DRY_RUN=1 ;;
    *)
      printf 'Usage: %s [--force] [--dry-run]\n' "$0" >&2
      exit 2
      ;;
  esac
done

script_dir=$(CDPATH= cd "$(dirname "$0")" && pwd)
repo_root=$(CDPATH= cd "$script_dir/.." && pwd)

mkdir -p "$STATE_DIR"

now=$(date +%s)
last=0
if [ -f "$STAMP_FILE" ]; then
  last=$(cat "$STAMP_FILE" 2>/dev/null || printf '0')
fi
age=$((now - last))

if [ "$FORCE" -eq 0 ] && [ "$age" -lt "$INTERVAL_SECONDS" ]; then
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '[%s] not due yet (age=%ss < %ss)\n' "$(date -u +%FT%TZ)" "$age" "$INTERVAL_SECONDS"
  fi
  exit 0
fi

if ! mkdir "$LOCK_DIR" 2>/dev/null; then
  printf '[%s] another weekly update is already running; skipping\n' "$(date -u +%FT%TZ)"
  exit 0
fi
trap 'rmdir "$LOCK_DIR" 2>/dev/null || true' EXIT

log() {
  printf '[%s] %s\n' "$(date -u +%FT%TZ)" "$1"
}

# If the Mac just booted and Wi-Fi is still connecting, skip without writing
# the stamp so the next hourly tick catches up automatically.
if ! curl -sfI --max-time 8 https://www.codeweavers.com/robots.txt >/dev/null 2>&1; then
  log "network not reachable yet; will retry on next tick"
  exit 0
fi

cd "$repo_root"

branch=$(git rev-parse --abbrev-ref HEAD)
if [ "$branch" != "main" ]; then
  log "repo is on branch '$branch' instead of main; aborting to avoid clobbering work"
  exit 1
fi

if [ -n "$(git status --porcelain)" ]; then
  log "repo has uncommitted changes; aborting to avoid mixing edits"
  exit 1
fi

if [ "$DRY_RUN" -eq 1 ]; then
  log "dry-run passed (due: age=${age}s, branch=main, clean tree, network ok)"
  exit 0
fi

log "starting weekly AnkerDeck refresh"
GIT_TERMINAL_PROMPT=0 git pull --ff-only origin main

log "fetching AnkerGames top 500 + trending 20 and CodeWeavers sitemap"
uv run scripts/refresh-snapshot.py

log "fetching live CrossOver Mac ratings via local Chrome"
if uv run scripts/fetch-crossover.py --snapshot data/weekly-snapshot.json --out data/crossover-ratings.json; then
  go run . -apply-ratings data/crossover-ratings.json
  # Reconcile data/crossover-slugs.json after applying fresh ratings.
  if [ -f data/crossover-slugs.json ]; then
    printf '[]\n' > data/crossover-slugs.json
  fi
else
  log "warning: live CrossOver fetch failed; keeping carried-forward ratings from prior snapshot"
fi

log "running Go tests"
go test -count=1 ./...

log "seeding local SQLite and Neon PostgreSQL"
go run . -seed data/weekly-snapshot.json
DATABASE_URL="$(neon connection-string --project-id "$NEON_PROJECT_ID" --pooled)" \
  ./scripts/seed-weekly.sh data/weekly-snapshot.json

if [ -n "$(git status --porcelain -- data/)" ]; then
  log "committing and pushing updated snapshot"
  git add data/weekly-snapshot.json data/crossover-ratings.json data/crossover-slugs.json
  git commit -m "chore(charts): weekly snapshot and CrossOver refresh"
  GIT_TERMINAL_PROMPT=0 git push origin main
else
  log "no data changes to commit"
fi

date +%s > "$STAMP_FILE"
log "weekly refresh complete"
