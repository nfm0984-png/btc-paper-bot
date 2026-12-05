"""Paper-only 'Long-shot $5 test' book.

Mirrors the V1 live-mirror's fills (read-only): same tickets, same ask, same +3¢ miss rule.
Bets with entry price under the cutoff (default 40¢) are sized at a flat long-shot stake
(default $5), or skipped if the learner has turned long shots off. All other bets use the
same 10% bankroll sizing, $150 cap, and 20% daily stop as the live bot.

This module never sends a Kalshi order and never reads or writes the live ledger,
V1/V2 learner files, or the Learning Bot. Its only files are:

  data/longshot_book.json       paper book / trades
  data/longshot_strategy.json   current learned parameters
  data/longshot_learning_log.json   learner history (written by longshot_learn.py)
  docs/longshot.json            dashboard payload
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import live_trader as LT

ROOT = Path(__file__).resolve().parent
BOOK_PATH = ROOT / "data" / "longshot_book.json"
STRATEGY_PATH = ROOT / "data" / "longshot_strategy.json"
LEARNING_LOG_PATH = ROOT / "data" / "longshot_learning_log.json"
PUBLISH_PATH = ROOT / "docs" / "longshot.json"
PT = ZoneInfo("America/Los_Angeles")

NAME = "Long-shot $5 test"
DEFAULT_CUTOFF = 0.40
DEFAULT_STAKE = 5.00
CUTOFFS = (0.30, 0.35, 0.40, 0.45, 0.50)
STAKES = (3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0)
STARTING_REASON = (
    "Starting settings: long-shot cutoff 40¢, flat $5, take long shots. Set Dec 5, 2026 (Noel)."
)


def _iso(d: datetime) -> str:
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pt(d: datetime) -> str:
    return d.astimezone(PT).strftime("%b %-d, %-I:%M %p PT")


def _round(n, d=2):
    return round(float(n) + 0.0, d)


def _atomic_write(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2) + "\n")
    tmp.replace(path)


def default_strategy() -> dict:
    return {
        "cutoff": DEFAULT_CUTOFF,
        "longshot_stake": DEFAULT_STAKE,
        "skip_longshots": False,
        "updated_at": None,
        "updated_at_pt": None,
        "change_reason": STARTING_REASON,
        "last_change": None,
    }


def default_book(now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    start = float(LT.BANKROLL_START)
    return {
        "name": NAME,
        "paper_only": True,
        "starting_balance": start,
        "cash": start,
        "equity": start,
        "pnl": 0.0,
        "wins": 0,
        "losses": 0,
        "stake": float(LT.target_stake() or LT.STAKE_MIN),
        "trades": [],
        "open_positions": [],
        "events": [],
        "created_at": _iso(now),
        "created_at_pt": _pt(now),
        "updated_at": _iso(now),
        "updated_at_pt": _pt(now),
    }


def load_json(path: Path, fallback):
    if not path.exists():
        return fallback
    try:
        return json.loads(path.read_text())
    except Exception:
        return fallback


def load_strategy() -> dict:
    raw = load_json(STRATEGY_PATH, None)
    out = default_strategy()
    if isinstance(raw, dict):
        if raw.get("cutoff") in CUTOFFS or raw.get("cutoff") in (30, 35, 40, 45, 50):
            c = float(raw["cutoff"])
            out["cutoff"] = c / 100.0 if c > 1 else c
        if raw.get("longshot_stake") is not None:
            try:
                s = float(raw["longshot_stake"])
                if 3.0 - 1e-9 <= s <= 10.0 + 1e-9:
                    out["longshot_stake"] = _round(s)
            except (TypeError, ValueError):
                pass
        if "skip_longshots" in raw:
            out["skip_longshots"] = bool(raw["skip_longshots"])
        for k in ("updated_at", "updated_at_pt", "change_reason", "last_change"):
            if raw.get(k) is not None:
                out[k] = raw[k]
    return out


def load_book(now: datetime | None = None) -> dict:
    raw = load_json(BOOK_PATH, None)
    if not isinstance(raw, dict):
        return default_book(now)
    base = default_book(now)
    base.update(raw)
    base["paper_only"] = True
    base["name"] = NAME
    if float(base.get("starting_balance") or 0) + 1e-9 < LT.BANKROLL_START:
        delta = _round(LT.BANKROLL_START - float(base.get("starting_balance") or 0))
        base["starting_balance"] = float(LT.BANKROLL_START)
        base["cash"] = _round(float(base.get("cash") or 0) + delta)
        if base.get("equity") is not None:
            base["equity"] = _round(float(base["equity"]) + delta)
    return base


def save_strategy(st: dict) -> None:
    _atomic_write(STRATEGY_PATH, st)


def save_book(book: dict) -> None:
    _atomic_write(BOOK_PATH, book)


def trade_totals(book: dict, today: str):
    rows = []
    for t in book.get("trades") or []:
        status = t.get("status")
        if status == "unfilled" or status == "skipped":
            continue
        total = float(t.get("total_in") or t.get("total") or 0)
        pt_day = t.get("pt_day") or ""
        if status == "closed":
            rows.append({"status": "settled", "pnl": float(t.get("pnl") or 0), "pt_day": pt_day, "total": total})
        elif status == "open":
            rows.append({"status": "filled", "pt_day": pt_day, "total": total})
    return LT.totals({"trades": rows}, today)


def is_longshot(entry_price: float, cutoff: float) -> bool:
    return float(entry_price) < float(cutoff) - 1e-12


def size_ticket(entry_price: float, tt: dict, strategy: dict):
    """Return (target, is_longshot, skip) or (None, is_longshot, skip)."""
    cutoff = float(strategy.get("cutoff") or DEFAULT_CUTOFF)
    longshot = is_longshot(entry_price, cutoff)
    if longshot and strategy.get("skip_longshots"):
        return None, True, True
    if longshot:
        target = min(max(float(strategy.get("longshot_stake") or DEFAULT_STAKE), 3.0), 10.0)
        avail = float(tt["available"])
        target = min(_round(target), avail)
        if target + 1e-9 < LT.STAKE_MIN:
            return None, True, False
        return target, True, False
    stake = LT.target_stake(tt)
    return stake, False, False


def _settlement_result(ticker: str, settled: list) -> str | None:
    if not ticker:
        return None
    for s in settled or []:
        if (s.get("ticker") or "") == ticker:
            r = (s.get("market_result") or s.get("result") or "").lower()
            if r in ("yes", "no"):
                return r
    return None


def settle_open(book: dict, settled: list, now: datetime) -> dict:
    cash = float(book.get("cash") or 0)
    trades = list(book.get("trades") or [])
    opens = list(book.get("open_positions") or [])
    kept = []
    events = list(book.get("events") or [])
    for pos in opens:
        result = _settlement_result(pos.get("ticker"), settled)
        if not result:
            kept.append(pos)
            continue
        side = (pos.get("side") or "").lower()
        n = float(pos.get("contracts") or 0)
        total = float(pos.get("total_in") or 0)
        won = side == result
        payout = _round(n if won else 0.0)
        pnl = _round(payout - total)
        cash = _round(cash + payout)
        rec = dict(pos)
        rec.update({
            "status": "closed",
            "result": result,
            "won": won,
            "payout": payout,
            "pnl": pnl,
            "settled_at": _iso(now),
            "settled_at_pt": _pt(now),
        })
        replaced = False
        for i, t in enumerate(trades):
            if t.get("ticker") == pos.get("ticker") and t.get("entry_time") == pos.get("entry_time") and t.get("side") == pos.get("side"):
                trades[i] = rec
                replaced = True
                break
        if not replaced:
            trades.append(rec)
        events.append(
            ("Won" if won else "Lost") + f" {side.upper()} {int(n)}x {pos.get('ticker')} · {('+' if pnl >= 0 else '−')}${abs(pnl):.2f}"
        )
    closed = [t for t in trades if t.get("status") == "closed"]
    wins = sum(1 for t in closed if (t.get("pnl") or 0) > 0)
    losses = sum(1 for t in closed if (t.get("pnl") or 0) <= 0)
    pnl = _round(sum(float(t.get("pnl") or 0) for t in closed))
    book["cash"] = cash
    book["open_positions"] = kept
    book["trades"] = trades
    book["events"] = events[-20:]
    book["wins"] = wins
    book["losses"] = losses
    book["pnl"] = pnl
    book["equity"] = _round(cash + sum(float(p.get("total_in") or 0) for p in kept))  # rough; mark later if needed
    # Equity without a live mark: cash + open cost (not marked). Fine for a paper test card.
    return book


def _v1_new_attempts(v1_book: dict, now: datetime) -> list[dict]:
    """Read-only: fills/misses the V1 live mirror recorded on this tick."""
    stamp = _iso(now)
    out = []
    for t in v1_book.get("trades") or []:
        if (t.get("entry_time") or "") != stamp:
            continue
        if t.get("status") in ("open", "unfilled"):
            out.append(t)
    return out


def _already(book: dict, ticker: str) -> bool:
    if not ticker:
        return False
    return any(t.get("ticker") == ticker for t in (book.get("trades") or []))


def step_from_v1(v1_book: dict, settled: list, now: datetime, market: dict | None = None) -> dict:
    """Advance the paper book from the V1 live-mirror's new fills. Never mutates v1_book."""
    book = load_book(now)
    strategy = load_strategy()
    book = settle_open(book, settled or [], now)
    today = now.astimezone(PT).strftime("%Y-%m-%d")
    attempts = _v1_new_attempts(v1_book or {}, now)
    events = list(book.get("events") or [])
    trades = list(book.get("trades") or [])
    opens = list(book.get("open_positions") or [])
    cash = float(book.get("cash") or 0)

    for att in attempts:
        ticker = att.get("ticker")
        if _already(book, ticker):
            continue
        side = (att.get("side") or "yes").lower()
        # Prefer the actual fill/ask as the entry price; fall back to the signal.
        entry = att.get("entry_price")
        if entry is None:
            entry = att.get("ask") if att.get("status") != "unfilled" else att.get("signal_price")
        entry = float(entry or att.get("signal_price") or 0)
        signal = float(att.get("signal_price") or entry)
        limit_px = float(att.get("limit_price") or LT.limit_price(signal))
        tt = trade_totals({**book, "trades": trades, "open_positions": opens}, today)
        stop = LT.daily_stop_limit(tt)
        target, longshot, skip = size_ticket(entry, tt, strategy)

        if att.get("status") == "unfilled":
            trades.append({
                "status": "unfilled", "ticker": ticker, "side": side, "contracts": 0,
                "signal_price": signal, "limit_price": limit_px, "entry_price": entry,
                "total_in": 0, "stake": 0, "longshot": longshot, "pt_day": today,
                "entry_time": _iso(now), "entry_time_pt": _pt(now),
                "reason": att.get("reason") or "V1 live mirror unfilled (ask past +3¢ limit)",
                "paper_only": True,
            })
            events.append("Unfilled (same as live mirror): ask past the +3¢ limit.")
            continue

        block = None
        if skip:
            block = "skipped long shot under %.0f¢ (learned setting)" % (float(strategy["cutoff"]) * 100)
        elif target is None:
            block = "bankroll cap: available $%.2f < $%.2f floor" % (tt["available"], LT.STAKE_MIN)
        elif LT.daily_stopped(tt):
            block = "daily $%.0f loss stop hit for %s" % (stop, today)
        else:
            sized = LT.size_at_limit(entry, target) if LT.MIN_PRICE <= entry <= LT.MAX_LIMIT else None
            if not sized:
                block = "price %.2f can't make a $%.2f ticket" % (entry, target)
            elif tt["realized_today"] - tt["open_today"] - sized[1] < -stop - 1e-9:
                block = "worst case would pass today's $%.0f loss stop" % stop
            elif tt["open_risk"] + sized[1] > tt["bankroll"] + 1e-9:
                block = "bankroll cap: open $%.2f + ticket $%.2f > $%.2f" % (tt["open_risk"], sized[1], tt["bankroll"])
            elif cash + 1e-9 < sized[1]:
                block = "not enough paper cash to size the ticket after fees"

        if block:
            trades.append({
                "status": "skipped", "ticker": ticker, "side": side, "contracts": 0,
                "signal_price": signal, "limit_price": limit_px, "entry_price": entry,
                "total_in": 0, "stake": 0, "longshot": longshot, "pt_day": today,
                "entry_time": _iso(now), "entry_time_pt": _pt(now),
                "reason": block, "paper_only": True,
            })
            events.append("Long-shot book skipped: " + block)
            continue

        n, planned = sized
        fee = LT.taker_fee(n, entry)
        cost = _round(n * entry)
        total = _round(cost + fee)
        cash = _round(cash - total)
        rec = {
            "status": "open", "ticker": ticker, "side": side, "contracts": n,
            "signal_price": signal, "limit_price": limit_px, "entry_price": entry,
            "entry_fee": fee, "cost": cost, "total_in": total, "amount_bought": total,
            "stake": _round(target), "planned_total": planned, "longshot": longshot,
            "cutoff": strategy["cutoff"], "pt_day": today,
            "entry_time": att.get("entry_time") or _iso(now),
            "entry_time_pt": att.get("entry_time_pt") or _pt(now),
            "close_time": att.get("close_time"), "strike": att.get("strike"),
            "paper_only": True,
        }
        trades.append(rec)
        opens.append(rec)
        kind = "long-shot $%.0f" % target if longshot else "10%% $%.0f" % target
        events.append(
            f"Opened {side.upper()} {n}x {ticker} @ {int(round(entry * 100))}¢ ({kind}, bought ${total:.2f})"
        )

    book["cash"] = _round(cash)
    book["open_positions"] = opens
    book["trades"] = trades
    book["events"] = events[-20:]
    closed = [t for t in trades if t.get("status") == "closed"]
    book["wins"] = sum(1 for t in closed if (t.get("pnl") or 0) > 0)
    book["losses"] = sum(1 for t in closed if (t.get("pnl") or 0) <= 0)
    book["pnl"] = _round(sum(float(t.get("pnl") or 0) for t in closed))
    book["equity"] = _round(cash + sum(float(p.get("total_in") or 0) for p in opens))
    tt = trade_totals(book, today)
    book["stake"] = float(LT.target_stake(tt) or LT.STAKE_MIN)
    book["updated_at"] = _iso(now)
    book["updated_at_pt"] = _pt(now)
    save_book(book)
    publish(book, strategy)
    return book


def publish(book: dict | None = None, strategy: dict | None = None, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    book = book or load_book(now)
    strategy = strategy or load_strategy()
    payload = {
        "paper_only": True,
        "name": NAME,
        "starting_balance": book.get("starting_balance"),
        "cash": book.get("cash"),
        "equity": book.get("equity"),
        "pnl": book.get("pnl"),
        "wins": book.get("wins") or 0,
        "losses": book.get("losses") or 0,
        "stake": book.get("stake"),
        "open_count": len(book.get("open_positions") or []),
        "open_cost": _round(sum(float(p.get("total_in") or 0) for p in (book.get("open_positions") or []))),
        "events": (book.get("events") or [])[-8:],
        "strategy": {
            "cutoff": strategy.get("cutoff"),
            "longshot_stake": strategy.get("longshot_stake"),
            "skip_longshots": bool(strategy.get("skip_longshots")),
            "updated_at": strategy.get("updated_at"),
            "updated_at_pt": strategy.get("updated_at_pt"),
            "change_reason": strategy.get("change_reason"),
            "last_change": strategy.get("last_change"),
        },
        "updated_at": book.get("updated_at") or _iso(now),
        "updated_at_pt": book.get("updated_at_pt") or _pt(now),
    }
    _atomic_write(PUBLISH_PATH, payload)
    return payload


def replay_candidate(trades: list, strategy: dict) -> dict:
    """Walk settled trades in time; size from prior realized only (no lookahead). Fees stay in the scaled P&L."""
    realized = 0.0
    wins = losses = taken = skipped = 0
    day_pnl = {}
    for t in trades:
        entry = float(t.get("entry_price") or t.get("signal_price") or 0)
        orig_total = float(t.get("total_in") or t.get("amount_bought") or 0) or None
        orig_pnl = float(t.get("pnl") or 0)
        pt_day = t.get("pt_day") or ""
        tt = {
            "realized": round(realized, 2),
            "bankroll": round(LT.BANKROLL_START + realized, 2),
            "open_risk": 0.0,
            "available": round(LT.BANKROLL_START + realized, 2),
            "realized_today": round(day_pnl.get(pt_day, 0.0), 2),
            "open_today": 0.0,
        }
        stop = LT.daily_stop_limit(tt)
        if tt["realized_today"] <= -stop + 1e-9:
            skipped += 1
            continue
        target, _longshot, skip = size_ticket(entry, tt, strategy)
        if skip or target is None:
            skipped += 1
            continue
        if tt["realized_today"] - target < -stop - 1e-9:
            skipped += 1
            continue
        if orig_total and orig_total > 1e-9:
            new_pnl = round(orig_pnl * (target / orig_total), 2)
        else:
            new_pnl = 0.0
        taken += 1
        realized = round(realized + new_pnl, 2)
        day_pnl[pt_day] = round(day_pnl.get(pt_day, 0.0) + new_pnl, 2)
        if new_pnl > 0:
            wins += 1
        else:
            losses += 1
    return {"pnl": realized, "wins": wins, "losses": losses, "taken": taken, "skipped": skipped}


def step_safe(v1_book, settled, now, market=None) -> dict | None:

    """Called from the trade loop. Any failure is swallowed so live/V1/V2 are untouched."""
    try:
        return step_from_v1(v1_book or {}, settled or [], now, market)
    except Exception as exc:  # noqa: BLE001
        print(f"  LONGSHOT: skipped this tick ({type(exc).__name__})", flush=True)
        return None
