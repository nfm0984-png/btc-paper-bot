#!/usr/bin/env python3
"""Paper Version 1 is a live-bot mirror: same V2 entries, 10% sizing, +3c fill, $150 cap, 20% stop."""
from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import bot
import live_trader as LT
from bot import iso_utc, utc_now
from tests.test_race import bull, market


def _state_with_books(now, v1=None, v2=None):
    race = bot.new_race(now, 2)
    race["reset_id"] = bot.RACE_RESET_ID
    race["race_number"] = 3
    if v1 is not None:
        race["v1"] = v1
    if v2 is not None:
        race["v2"] = v2
    return {"race": race, "race_archive": []}


def _v2_fresh_buy(now, *, ticker="KXBTC15M-TEST-A", side="yes", price=0.50, stake=4.0, strike=60400):
    book = bot.new_race_book("v2", now)
    pos = {
        "ticker": ticker,
        "side": side,
        "entry_price": price,
        "stake": stake,
        "entry_time": iso_utc(now),
        "close_time": now + timedelta(minutes=10),
        "strike": strike,
        "contracts": 8,
        "total_in": 4.0,
    }
    book["position"] = pos
    book["open_positions"] = [pos]
    return book


def test_mirror_fills_at_ask_when_within_3c():
    now = utc_now()
    v2 = _v2_fresh_buy(now, price=0.50, stake=8.0)  # V2 $8 still uses the live 10% stake ($15 at $150)
    m = market(now, yes=0.52, no=0.49)  # 52c ask is +2c, within +3c
    book = bot.new_v1_mirror_book(now)
    out, sig = bot.step_v1_live_mirror(book, v2, m, [], now, btc_price=60540)
    assert sig.action == "HOLD"
    assert "BOUGHT YES" in sig.label
    assert len(out["open_positions"]) == 1
    pos = out["open_positions"][0]
    assert pos["entry_price"] == 0.52  # filled at the ask, not the 50c signal
    assert pos["signal_price"] == 0.50
    assert pos["limit_price"] == LT.limit_price(0.50) == 0.53
    assert pos["stake"] == 15.0
    assert out["stake"] == 15.0
    assert pos["paper_only"] is True
    assert out["cash"] == bot.round_money(LT.BANKROLL_START - pos["total_in"])
    assert out["starting_balance"] == LT.BANKROLL_START
    assert any(t["status"] == "open" for t in out["trades"])
    assert out["short_name"] == bot.V1_MIRROR_LABEL


def test_mirror_records_unfilled_when_ask_is_past_limit():
    now = utc_now()
    v2 = _v2_fresh_buy(now, price=0.50)
    m = market(now, yes=0.54, no=0.47)  # 54c ask is +4c, over the 53c limit
    book = bot.new_v1_mirror_book(now)
    out, sig = bot.step_v1_live_mirror(book, v2, m, [], now, btc_price=60540)
    assert sig.action == "NO_FILL"
    assert "UNFILLED" in sig.label
    assert out["open_positions"] == []
    assert out["cash"] == LT.BANKROLL_START
    misses = [t for t in out["trades"] if t["status"] == "unfilled"]
    assert len(misses) == 1
    assert misses[0]["signal_price"] == 0.50
    assert misses[0]["limit_price"] == 0.53
    assert misses[0]["ask"] == 0.54
    assert misses[0]["contracts"] == 0
    assert any(c["action"] == "NO_FILL" for c in out["checks"])
    # One attempt per window: a later tick must not retry.
    later = now + timedelta(minutes=5)
    out2, sig2 = bot.step_v1_live_mirror(out, _v2_fresh_buy(later, price=0.50), m, [], later, btc_price=60540)
    assert sig2.action == "WAIT"
    assert "already used this window" in (sig2.reason or "")
    assert sum(1 for t in out2["trades"] if t["status"] == "unfilled") == 1
    assert out2["open_positions"] == []


def test_mirror_waits_when_v2_did_not_open_this_tick():
    now = utc_now()
    v2 = bot.new_race_book("v2", now)
    book = bot.new_v1_mirror_book(now)
    out, sig = bot.step_v1_live_mirror(book, v2, market(now), [], now, btc_price=60540)
    assert sig.action == "WAIT"
    assert out["trades"] == []
    assert out["open_positions"] == []
    assert out["cash"] == LT.BANKROLL_START


def test_daily_stop_and_bankroll_cap_reuse_live_limits():
    now = utc_now()
    # Already down $30 today -> stop, even on a fillable V2 signal.
    # Prior-day +$30 keeps the bankroll at $150 so the 20% stop stays $30.
    stopped = bot.new_v1_mirror_book(now)
    yesterday = (now - timedelta(days=1)).astimezone(LT.PT).strftime("%Y-%m-%d")
    today = now.astimezone(LT.PT).strftime("%Y-%m-%d")
    stopped["trades"] = [
        {"ticker": "PRIORWIN", "side": "yes", "status": "closed", "pnl": 30.0,
         "pt_day": yesterday, "total_in": 15.0, "entry_time": iso_utc(now - timedelta(days=1))},
        {"ticker": "OLD", "side": "yes", "status": "closed", "pnl": -30.0,
         "pt_day": today, "total_in": 15.0, "entry_time": iso_utc(now - timedelta(hours=1))},
    ]
    out, sig = bot.step_v1_live_mirror(stopped, _v2_fresh_buy(now, price=0.50), market(now, yes=0.50), [], now)
    assert sig.action == "WAIT"
    assert "daily $30 loss stop" in sig.reason
    assert out["open_positions"] == []

    # Worst-case $15 ticket after -$16 also blocks (same inequality as live_trader).
    tight = bot.new_v1_mirror_book(now)
    tight["trades"] = [
        {"ticker": "PRIORWIN2", "side": "yes", "status": "closed", "pnl": 16.0,
         "pt_day": yesterday, "total_in": 15.0, "entry_time": iso_utc(now - timedelta(days=1))},
        {"ticker": "OLD2", "side": "yes", "status": "closed", "pnl": -16.0,
         "pt_day": today, "total_in": 16.0, "entry_time": iso_utc(now - timedelta(hours=1))},
    ]
    out2, sig2 = bot.step_v1_live_mirror(tight, _v2_fresh_buy(now, ticker="KXBTC15M-TEST-B", price=0.50), market(now, ticker="KXBTC15M-TEST-B", yes=0.50), [], now)
    assert "worst case would pass today's $30 loss stop" in sig2.reason
    assert out2["open_positions"] == []

    # $150 cap: $146 already open from *yesterday* (so the daily stop does not fire first).
    capped = bot.new_v1_mirror_book(now)
    capped["trades"] = [{
        "ticker": "OPENX", "side": "yes", "status": "open",
        "pt_day": yesterday,
        "total_in": 146.0, "entry_time": iso_utc(now - timedelta(days=1)),
        "contracts": 80,
    }]
    # Keep the open ticket in the trade log only so settle_open_positions does not
    # try to refresh a fake ticker on the network. Risk maths still see $146 open.
    capped["cash"] = 4.0
    out3, sig3 = bot.step_v1_live_mirror(capped, _v2_fresh_buy(now, price=0.50), market(now, yes=0.50), [], now)
    assert "bankroll cap" in sig3.reason
    assert out3["open_positions"] == []


def test_ensure_archives_old_v1_and_leaves_v2_alone():
    now = utc_now()
    old_v1 = bot.new_race_book("v1", now)
    old_v1["cash"] = 88.0
    old_v1["equity"] = 88.0
    old_v1["trades"] = [{"ticker": "KEEP-V1", "status": "closed", "pnl": -12.0, "entry_time": iso_utc(now - timedelta(days=1))}]
    old_v1["short_name"] = "Version 1.2"
    old_v1["name"] = "Chart-Confirmed Active"
    v2 = bot.new_race_book("v2", now)
    v2["cash"] = 97.5
    v2["trades"] = [{"ticker": "KEEP-V2", "status": "open", "amount_bought": 4.0}]
    state = _state_with_books(now, v1=old_v1, v2=v2)
    v2_before = dict(state["race"]["v2"])
    race = bot.ensure_v1_live_mirror(state, now)
    assert race["v1"]["live_mirror"] is True
    assert race["v1"]["live_mirror_id"] == bot.V1_MIRROR_ID
    assert race["v1"]["starting_balance"] == LT.BANKROLL_START
    assert race["v1"]["cash"] == LT.BANKROLL_START
    assert race["v1"]["trades"] == []
    assert race["v1"]["short_name"] == bot.V1_MIRROR_LABEL
    assert race["v1"]["stake"] == 15.0
    # V2 standing is untouched.
    assert race["v2"]["cash"] == 97.5
    assert race["v2"]["trades"][0]["ticker"] == "KEEP-V2"
    assert race["v2"]["starting_balance"] == v2_before["starting_balance"]
    # Old V1 history is archived, not deleted.
    hist = [a for a in state["race_archive"] if a.get("kind") == "v1_history"]
    assert len(hist) == 1
    assert hist[0]["books"]["v1"]["trades"][0]["ticker"] == "KEEP-V1"
    assert "live paper mirror" in hist[0]["label"]
    # Second call is a no-op (does not re-archive the new book).
    bot.ensure_v1_live_mirror(state, now + timedelta(minutes=1))
    assert len([a for a in state["race_archive"] if a.get("kind") == "v1_history"]) == 1
    assert state["race"]["v1"]["cash"] == LT.BANKROLL_START


def test_lift_race_does_not_raise_mirror_bankroll():
    now = utc_now()
    race = bot.new_race(now, 2)
    race["v1"] = bot.new_v1_mirror_book(now)
    race["v2"]["starting_balance"] = 40.0
    race["v2"]["cash"] = 40.0
    race["starting_balance"] = 40.0
    bot.lift_race(race)
    assert race["v1"]["starting_balance"] == LT.BANKROLL_START
    assert race["v1"]["cash"] == LT.BANKROLL_START
    assert race["v2"]["starting_balance"] == 100.0


def test_run_race_mirrors_v2_and_does_not_change_v2_path():
    now = utc_now()
    state = _state_with_books(now)
    # Seed an old V1 history book so the archive path runs.
    state["race"]["v1"]["trades"] = [{"ticker": "HIST", "status": "closed", "pnl": 1.0, "entry_time": iso_utc(now - timedelta(days=1))}]
    state["race"]["v1"]["cash"] = 101.0
    m = market(now, yes=0.58, no=0.43)
    # First, V2 should still take its usual strict-rules entry when charts + fair value agree.
    # Use the same bullish fixtures as the V2 race tests.
    feats = {"fair_yes": 0.70, "fair_no": 0.30}
    params = bot.StrategyParams()
    race_out, sig1, sig2 = bot.run_race(
        state, m, [], bull(), bull(), 60540, now, params=params, features=feats, strategy_version=2,
    )
    assert race_out["v1_retired"] is False
    assert race_out["v1"]["live_mirror"] is True
    assert race_out["v1"]["starting_balance"] == LT.BANKROLL_START
    # V2 book is the $100 race book, not the $150 live cap.
    assert race_out["v2"]["starting_balance"] == bot.RACE_STARTING
    # Old V1 history preserved.
    assert any(a.get("kind") == "v1_history" for a in state["race_archive"])
    # Live trader must still be pointed at V2 — this function does not call it.
    src = Path(bot.__file__).read_text()
    assert "live_trader.step((race or {}).get(\"v2\")" in src or "live_trader.step((race or {}).get('v2')" in src
    # Mirror never sends orders.
    assert "kreq(" not in Path(bot.__file__).read_text().split("def step_v1_live_mirror")[1].split("def step_v1_book")[0]


def test_existing_book_stake_refreshes_to_percent():
    now = utc_now()
    v2 = bot.new_race_book("v2", now)
    book = bot.new_v1_mirror_book(now)
    book["stake"] = 4.0
    out, sig = bot.step_v1_live_mirror(book, v2, market(now), [], now, btc_price=60540)
    assert sig.action == "WAIT"
    assert out["stake"] == 15.0
    assert out["badge"] == "LIVE MIRROR · 10% · $5–$50 · +3¢ FILL"


def test_constants_stay_in_sync_with_live_trader():
    assert LT.FILL_TOLERANCE == 0.03
    assert LT.STAKE_PCT == 0.10
    assert LT.STAKE_MIN == 5.0
    assert LT.STAKE_MAX == 50.0
    assert LT.BANKROLL_START == 150.0
    assert LT.STOP_PCT == 0.20
    assert LT.daily_stop_limit() == 30.0
    assert LT.limit_price(0.62) == 0.65
    gates = bot.v1_mirror_gates_payload()
    assert gates["params"]["fill_tolerance"] == 0.03
    assert gates["params"]["stake"] == 15.0
    assert gates["params"]["stake_pct"] == 0.10
    assert gates["params"]["daily_loss_stop"] == 30.0


def test_existing_mirror_book_is_lifted_to_live_cap():
    now = utc_now()
    state = _state_with_books(now, v1=bot.new_v1_mirror_book(now))
    # Simulate the pre-change $50 mirror book with a settled trade still on it.
    v1 = state["race"]["v1"]
    v1["starting_balance"] = 50.0
    v1["cash"] = 54.0
    v1["equity"] = 54.0
    v1["trades"] = [{"ticker": "KEEP", "status": "closed", "pnl": 4.0, "entry_time": iso_utc(now - timedelta(hours=2))}]
    race = bot.ensure_v1_live_mirror(state, now)
    assert race["v1"]["starting_balance"] == 150.0
    assert race["v1"]["cash"] == 154.0
    assert race["v1"]["equity"] == 154.0
    assert race["v1"]["trades"][0]["ticker"] == "KEEP"
    assert race["v1"]["live_mirror_id"] == bot.V1_MIRROR_ID
    # Does not re-archive or reset.
    assert not any(a.get("kind") == "v1_history" for a in state.get("race_archive") or [])


if __name__ == "__main__":
    test_mirror_fills_at_ask_when_within_3c()
    test_mirror_records_unfilled_when_ask_is_past_limit()
    test_mirror_waits_when_v2_did_not_open_this_tick()
    test_daily_stop_and_bankroll_cap_reuse_live_limits()
    test_ensure_archives_old_v1_and_leaves_v2_alone()
    test_lift_race_does_not_raise_mirror_bankroll()
    test_run_race_mirrors_v2_and_does_not_change_v2_path()
    test_existing_book_stake_refreshes_to_percent()
    test_constants_stay_in_sync_with_live_trader()
    test_existing_mirror_book_is_lifted_to_live_cap()
    print("All v1 live-mirror checks passed.")
