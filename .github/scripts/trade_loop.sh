#!/usr/bin/env bash
# Hourly paper-trade loop: run bot.py every 5 minutes for ~45–50 minutes,
# then exit (overlapping scheduled runs queue via the concurrency group). Used by trade.yml.
set -euo pipefail

ROOT="${TRADE_LOOP_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
cd "$ROOT"

SINGLE_SHOT="${SINGLE_SHOT:-false}"
TICKS_RAW="${TICKS:-10}"
# GitHub boolean inputs arrive as the strings "true" / "false".
if [[ "${SINGLE_SHOT}" == "true" || "${SINGLE_SHOT}" == "True" || "${SINGLE_SHOT}" == "1" ]]; then
  TICKS=1
else
  TICKS="${TICKS_RAW}"
fi
# Clamp to 1–11 ticks (~0–50 minutes of spacing).
if ! [[ "${TICKS}" =~ ^[0-9]+$ ]]; then
  TICKS=10
fi
if (( TICKS < 1 )); then TICKS=1; fi
if (( TICKS > 11 )); then TICKS=11; fi

git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"

START_EPOCH="$(date +%s)"
# Hard stop ~50 minutes after start (job timeout is 56 min).
# GitHub often starts scheduled runs 20-50 min late (e.g. :52/:56 UTC on Nov 27),
# so cutting the loop off 8 min before the next :02 left late runs doing a single
# tick and idled the book for ~an hour. The paper-trade concurrency group queues
# any overlapping run, so we no longer stop early for the next cron.
DEADLINE=$(( START_EPOCH + 50 * 60 ))
# Always allow at least the first tick even if we started late.
if (( DEADLINE <= START_EPOCH )); then
  DEADLINE=$(( START_EPOCH + 60 ))
fi

echo "Paper-trade loop: ticks=${TICKS} single_shot=${SINGLE_SHOT} deadline_in=$(( DEADLINE - START_EPOCH ))s"

# Files only the trader writes (the learner never touches them). On a git conflict these are
# re-applied on top of a clean copy of origin/main so a real-money order/ledger record is never lost.
TRADER_FILES=(data/state.json data/backtest.json docs/data.json data/live_private.json docs/live.json data/longshot_book.json docs/longshot.json data/combos.json docs/coins.json data/coins/ETH.json data/coins/SOL.json data/coins/XRP.json data/coins/DOGE.json data/coins/BNB.json data/coins/HYPE.json data/coins/NEAR.json data/coins/ZEC.json)

# Recover from a rebase conflict WITHOUT re-running bot.py (so no order can ever be sent twice):
# save this tick's trader-owned files, resync the local clone to origin/main, put the saved files back,
# let learn.py --merge-dashboard re-inject the learner's strategy/learning payload into docs/data.json,
# and commit. Learner-owned files (strategy_config, history, learning_log, learning.json) come from origin.
# Local clone only; the remote is never force-pushed.
resync_and_reapply() {
  git rebase --abort >/dev/null 2>&1 || true
  local tmp f base
  tmp="$(mktemp -d)"
  for f in "${TRADER_FILES[@]}"; do
    if [[ -f "$f" ]]; then
      mkdir -p "$tmp/$(dirname "$f")"
      cp -p "$f" "$tmp/$f" || { echo "Could not save $f; leaving the tree untouched."; return 1; }
      if [[ ! -s "$tmp/$f" ]] || ! python3 -c 'import json,sys; json.load(open(sys.argv[1]))' "$tmp/$f" 2>/dev/null; then
        echo "Saved copy of $f is empty or not valid JSON; refusing to resync."
        return 1
      fi
    fi
  done
  git fetch origin main || { echo "Fetch failed; leaving the tree untouched."; return 1; }
  # Only the trader writes the live ledger. If origin's copy changed since our base, someone else wrote
  # it and overlaying ours could drop an order record, so stop and keep our local copy.
  base="$(git merge-base HEAD origin/main 2>/dev/null || true)"
  if [[ -n "$base" ]] && ! git diff --quiet "$base" origin/main -- data/live_private.json; then
    echo "::error::LEDGER DIVERGED: origin changed data/live_private.json since our base; keeping the local ledger and NOT resyncing."
    return 1
  fi
  git checkout -f -B main origin/main >/dev/null 2>&1 || { echo "Could not resync to origin/main."; return 1; }
  for f in "${TRADER_FILES[@]}"; do
    if [[ -f "$tmp/$f" ]]; then
      mkdir -p "$(dirname "$f")"
      cp -p "$tmp/$f" "$f"
    fi
  done
  if [[ -f learn.py ]]; then
    python3 learn.py --merge-dashboard || true
  fi
  for f in "${TRADER_FILES[@]}" docs/learning.json; do
    [[ -f "$f" ]] && git add "$f"
  done
  if ! git diff --staged --quiet; then
    git commit -m "chore: update Kalshi 15m paper book (resynced after conflict) $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  fi
  rm -rf "$tmp"
  return 0
}

push_with_retry() {
  local i
  for i in 1 2 3 4 5 6; do
    if git pull --rebase origin main; then
      if [[ -f learn.py ]]; then
        python3 learn.py --merge-dashboard || true
        # merge-dashboard also refreshes docs/learning.json; stage it too so an
        # unstaged file can never block the next `git pull --rebase`.
        git add docs/data.json docs/learning.json
        if ! git diff --staged --quiet; then
          git commit -m "chore: keep learning payload on dashboard $(date -u +%Y-%m-%dT%H:%M:%SZ)"
        fi
      fi
    else
      echo "Rebase conflict (attempt $i); resyncing to origin and re-applying this tick's trader state."
      if ! resync_and_reapply; then
        sleep $((i * 8))
        continue
      fi
    fi
    if git push origin HEAD:main; then
      echo "Push succeeded on attempt $i."
      return 0
    fi
    echo "Push rejected (attempt $i); retrying."
    sleep $((i * 8))
  done
  echo "Failed to push paper-book commit after retries (state stays in the local clone; the loop keeps going)."
  return 1
}

run_tick() {
  local tick_no="$1"
  echo "======== tick ${tick_no}/${TICKS} at $(date -u +%Y-%m-%dT%H:%M:%SZ) ========"
  # Pull first so we never overwrite a concurrent learner (or a previous tick) commit.
  # Drop any stray generated-file edits left by a failed push so the rebase can't wedge the loop.
  git checkout -- docs/learning.json 2>/dev/null || true
  if ! git pull --rebase origin main; then
    echo "Pre-tick rebase failed; aborting rebase and continuing with local tree."
    git rebase --abort || true
  fi
  # A failed tick must not end the whole loop (that is what left multi-minute holes). Anything bot.py
  # already wrote (including a live ledger) stays in the tree and is committed by the next good tick.
  if ! python3 bot.py; then
    echo "::warning::bot.py failed on tick ${tick_no}; continuing with the next tick."
    TICK_FAILURES=$((TICK_FAILURES + 1))
    return 0
  fi

  # Paper-only coin bots + Combos (coins.py). Isolated: never places orders, a failure never blocks the BTC tick.
  if [[ -f coins.py ]]; then
    timeout 150 python3 coins.py || echo "::warning::coins.py failed or timed out on tick ${tick_no}; BTC tick unaffected."
  fi
  for f in data/combos.json docs/coins.json data/coins/*.json; do
    [[ -f "$f" ]] && git add "$f"
  done

  git add data/state.json data/backtest.json docs/data.json
  if [[ -f data/live_private.json ]]; then
    git add data/live_private.json
  fi
  if [[ -f docs/live.json ]]; then
    git add docs/live.json
  fi
  if [[ -f data/longshot_book.json ]]; then
    git add data/longshot_book.json
  fi
  if [[ -f docs/longshot.json ]]; then
    git add docs/longshot.json
  fi
  if [[ -f docs/learning.json ]]; then
    git add docs/learning.json
  fi
  if [[ -f data/strategy_config.json ]]; then
    git add data/strategy_config.json
  fi
  # Commit + push only when the live paper book or dashboard actually changed.
  if git diff --staged --quiet; then
    echo "No paper-book changes to commit on tick ${tick_no}."
    return 0
  fi
  git commit -m "chore: update Kalshi 15m paper book $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  push_with_retry
}

# Keep the loop alive: start the next run right as this one ends. A workflow_dispatch made with the
# job token is allowed to start a run; it waits in the paper-trade concurrency group until this run
# finishes, so two loops can never trade at once.
chain_next_run() {
  [[ "${CHAIN:-false}" == "true" ]] || { echo "Chaining off for this run."; return 0; }
  [[ "${TICKS}" != "1" ]] || { echo "Single-tick run; not chaining."; return 0; }
  if ! command -v gh >/dev/null 2>&1 || [[ -z "${GH_TOKEN:-}" ]]; then
    echo "gh/GH_TOKEN unavailable; relying on cron and the watchdog."
    return 0
  fi
  local waiting
  waiting="$(gh run list --workflow trade.yml --limit 30 --json status \
    --jq '[.[] | select(.status=="queued" or .status=="pending" or .status=="waiting" or .status=="requested")] | length' 2>/dev/null || echo 0)"
  if [[ "${waiting}" != "0" ]]; then
    echo "A run is already queued behind this one (${waiting}); not dispatching another."
    return 0
  fi
  if gh workflow run trade.yml --ref main -f chain=true; then
    echo "Queued the next trade loop (starts when this run finishes)."
  else
    echo "::warning::Could not queue the next loop; cron and the watchdog will cover it."
  fi
}

TICK_FAILURES=0
LAST_PUSH_OK=1

# Lets tests `source` this file and call the functions without starting the loop.
if [[ "${BASH_SOURCE[0]}" != "$0" ]]; then
  return 0
fi
for (( i=1; i<=TICKS; i++ )); do
  NOW="$(date +%s)"
  if (( i > 1 && NOW >= DEADLINE )); then
    echo "Deadline reached before tick ${i}; exiting cleanly so the next hourly run can start."
    break
  fi
  TICK_START="$(date +%s)"
  if run_tick "$i"; then LAST_PUSH_OK=1; else LAST_PUSH_OK=0; fi
  if (( i >= TICKS )); then
    break
  fi
  NOW="$(date +%s)"
  NEXT_START=$(( TICK_START + 5 * 60 ))
  if (( NEXT_START >= DEADLINE )); then
    echo "Next tick would pass the deadline; exiting after tick ${i}."
    break
  fi
  SLEEP_FOR=$(( NEXT_START - NOW ))
  if (( SLEEP_FOR < 1 )); then
    SLEEP_FOR=1
  fi
  echo "Sleeping ${SLEEP_FOR}s until the next 5-minute tick…"
  sleep "${SLEEP_FOR}"
done

# If the last push failed, give the unpushed state one more try before the runner goes away.
if [[ "${LAST_PUSH_OK}" != "1" ]]; then
  if push_with_retry; then LAST_PUSH_OK=1; fi
fi

chain_next_run

echo "Paper-trade loop finished at $(date -u +%Y-%m-%dT%H:%M:%SZ) (tick failures: ${TICK_FAILURES})."
if [[ "${LAST_PUSH_OK}" != "1" ]]; then
  echo "::error::Final state could not be pushed to origin."
  exit 1
fi
