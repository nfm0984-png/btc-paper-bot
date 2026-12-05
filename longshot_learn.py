"""Hourly walk-forward tuner for the paper-only Long-shot $5 test book.

Isolated by design:
  * Reads only data/longshot_book.json and data/longshot_strategy.json.
  * Writes only data/longshot_strategy.json, data/longshot_learning_log.json, and docs/longshot.json.
  * Does not import learn.py, bot.py, or the Learning Bot.
  * Does not read or write data/strategy_config.json, data/history_windows.json,
    data/learning_log.json, data/state.json, docs/data.json, docs/learning.json,
    data/live_private.json, or docs/live.json.
  * Does not change live orders or live_trader settings.
  * Learns only from this book's own settled paper trades (entry signals were copied
    read-only from the V1 live mirror at the time of the trade).

It may adjust three paper-only parameters: the long-shot price cutoff
(30/35/40/45/50¢), the long-shot stake ($3–$10), and whether to skip long shots
entirely. Normal (non-long-shot) bets stay at 10% of bankroll. A candidate is
promoted only when its unseen (newest ~30%) after-fee dollar P&L is at least $0.50
better than the current setting. A 3-hour cooldown applies. Runs from the existing
Hourly Learn workflow after the V2 learner; this script is its own code path.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import longshot as LS

PT = ZoneInfo("America/Los_Angeles")
PROMOTE_MIN = 0.50
COOLDOWN = timedelta(hours=3)
MIN_SETTLED = 10
MIN_VALID = 3


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(d: datetime) -> str:
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pt(d: datetime) -> str:
    return d.astimezone(PT).strftime("%b %-d, %-I:%M %p PT")


def settled_trades(book: dict) -> list[dict]:
    rows = [t for t in (book.get("trades") or []) if t.get("status") == "closed" and t.get("entry_time")]
    rows.sort(key=lambda t: t.get("entry_time") or "")
    return rows


def candidates():
    out = []
    for cutoff in LS.CUTOFFS:
        out.append({"cutoff": cutoff, "longshot_stake": LS.DEFAULT_STAKE, "skip_longshots": True})
        for stake in LS.STAKES:
            out.append({"cutoff": cutoff, "longshot_stake": stake, "skip_longshots": False})
    return out


def _label(s: dict) -> str:
    if s.get("skip_longshots"):
        return "skip long shots under %.0f¢ (others 10%%)" % (float(s["cutoff"]) * 100)
    return "flat $%.0f under %.0f¢ (others 10%%)" % (float(s["longshot_stake"]), float(s["cutoff"]) * 100)


def replay(trades, strategy):
    return LS.replay_candidate(trades, strategy)


def maybe_promote(now: datetime | None = None) -> dict:
    now = now or _now()
    book = LS.load_book(now)
    current = LS.load_strategy()
    rows = settled_trades(book)
    log = LS.load_json(LS.LEARNING_LOG_PATH, {"runs": []})
    if not isinstance(log, dict):
        log = {"runs": []}
    runs = list(log.get("runs") or [])

    result = {
        "at": _iso(now),
        "at_pt": _pt(now),
        "promoted": False,
        "reason": "",
        "n_settled": len(rows),
        "current": {
            "cutoff": current["cutoff"],
            "longshot_stake": current["longshot_stake"],
            "skip_longshots": current["skip_longshots"],
        },
    }

    if len(rows) < MIN_SETTLED:
        result["reason"] = (
            f"No change: only {len(rows)} settled paper trades (need {MIN_SETTLED}) to walk-forward test."
        )
    else:
        last = current.get("updated_at")
        cooled = True
        if last:
            try:
                prev = datetime.fromisoformat(str(last).replace("Z", "+00:00"))
                if now - prev < COOLDOWN:
                    cooled = False
                    result["reason"] = "No change: 3-hour promotion cooldown still running."
            except ValueError:
                pass
        if cooled:
            split = max(MIN_SETTLED - MIN_VALID, int(round(len(rows) * 0.70)))
            if len(rows) - split < MIN_VALID:
                split = len(rows) - MIN_VALID
            train, valid = rows[:split], rows[split:]
            cur_unseen = replay(valid, current)
            best = None
            best_score = cur_unseen["pnl"]
            for cand in candidates():
                if (
                    cand["cutoff"] == current["cutoff"]
                    and bool(cand["skip_longshots"]) == bool(current["skip_longshots"])
                    and (cand["skip_longshots"] or abs(cand["longshot_stake"] - float(current["longshot_stake"])) < 1e-9)
                ):
                    continue
                score = replay(valid, cand)["pnl"]
                if score > best_score + 1e-9:
                    best = cand
                    best_score = score
            improve = round(best_score - cur_unseen["pnl"], 2) if best else 0.0
            result["unseen_n"] = len(valid)
            result["current_unseen_pnl"] = cur_unseen["pnl"]
            if not best or improve < PROMOTE_MIN - 1e-9:
                result["reason"] = (
                    f"Kept {_label(current)}: no other setting beat it by ${PROMOTE_MIN:.2f} on "
                    f"{len(valid)} unseen windows after fees (current unseen {cur_unseen['pnl']:+.2f})."
                )
            else:
                train_ok = replay(train, best)
                reason = (
                    f"Promoted {_label(best)} over {_label(current)}: unseen after-fee P&L "
                    f"{best_score:+.2f} vs {cur_unseen['pnl']:+.2f} ({improve:+.2f} on {len(valid)} windows). "
                    f"Train {train_ok['pnl']:+.2f} on {len(train)} windows. Paper only."
                )
                current = dict(current)
                current["cutoff"] = best["cutoff"]
                current["longshot_stake"] = best["longshot_stake"]
                current["skip_longshots"] = best["skip_longshots"]
                current["updated_at"] = _iso(now)
                current["updated_at_pt"] = _pt(now)
                current["change_reason"] = reason
                current["last_change"] = {
                    "from": result["current"],
                    "to": {k: best[k] for k in ("cutoff", "longshot_stake", "skip_longshots")},
                    "unseen_improve": improve,
                    "unseen_n": len(valid),
                    "at": _iso(now),
                    "at_pt": _pt(now),
                }
                LS.save_strategy(current)
                result["promoted"] = True
                result["reason"] = reason
                result["promoted_to"] = {k: best[k] for k in ("cutoff", "longshot_stake", "skip_longshots")}
                result["unseen_improve"] = improve

    runs.append(result)
    log["runs"] = runs[-60:]
    log["updated_at"] = _iso(now)
    log["updated_at_pt"] = _pt(now)
    LS._atomic_write(LS.LEARNING_LOG_PATH, log)
    LS.publish(book, current, now)
    print(f"  LONGSHOT LEARN: {'PROMOTED' if result['promoted'] else 'KEPT'} — {result['reason']}", flush=True)
    return result


def main():
    maybe_promote()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
