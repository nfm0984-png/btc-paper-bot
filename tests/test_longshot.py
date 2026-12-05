#!/usr/bin/env python3
"""Paper-only Long-shot $5 test: sizing, isolation, and walk-forward promotion."""
from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import longshot as LS
import longshot_learn as LL
import live_trader as LT


NOW = datetime(2026, 12, 5, 20, 40, 0, tzinfo=timezone.utc)


def _isolate(tmp: Path):
    LS.BOOK_PATH = tmp / "longshot_book.json"
    LS.STRATEGY_PATH = tmp / "longshot_strategy.json"
    LS.LEARNING_LOG_PATH = tmp / "longshot_learning_log.json"
    LS.PUBLISH_PATH = tmp / "longshot.json"
    # Reset any cached defaults by writing nothing yet.


def _v1_fill(now, ticker="KXBTC15M-TEST-A", side="yes", price=0.35, signal=0.34):
    return {
        "trades": [{
            "status": "open",
            "ticker": ticker,
            "side": side,
            "entry_price": price,
            "signal_price": signal,
            "limit_price": LT.limit_price(signal),
            "entry_time": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "contracts": 10,
            "total_in": 6.0,
        }]
    }


def test_under_cutoff_uses_flat_five():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _isolate(tmp)
        book = LS.step_from_v1(_v1_fill(NOW, price=0.35), [], NOW)
        assert len(book["open_positions"]) == 1
        pos = book["open_positions"][0]
        assert pos["longshot"] is True
        assert pos["stake"] == 5.0
        assert pos["total_in"] >= 5.0 - 1e-9
        assert pos["paper_only"] is True
        # Does not consume more than a couple cents past the $5 stake.
        assert pos["total_in"] < 5.0 + 1.0


def test_at_or_above_cutoff_uses_ten_percent():
    with tempfile.TemporaryDirectory() as d:
        _isolate(Path(d))
        book = LS.step_from_v1(_v1_fill(NOW, price=0.50, signal=0.48), [], NOW)
        pos = book["open_positions"][0]
        assert pos["longshot"] is False
        assert pos["stake"] == 15.0
        assert pos["total_in"] >= 15.0 - 1e-9


def test_skip_setting_passes_on_long_shots():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _isolate(tmp)
        LS.save_strategy({**LS.default_strategy(), "skip_longshots": True})
        book = LS.step_from_v1(_v1_fill(NOW, price=0.35), [], NOW)
        assert book["open_positions"] == []
        skips = [t for t in book["trades"] if t["status"] == "skipped"]
        assert len(skips) == 1
        assert "skipped long shot" in skips[0]["reason"]


def test_does_not_mutate_v1_book():
    with tempfile.TemporaryDirectory() as d:
        _isolate(Path(d))
        v1 = _v1_fill(NOW)
        before = json.dumps(v1, sort_keys=True)
        LS.step_from_v1(v1, [], NOW)
        assert json.dumps(v1, sort_keys=True) == before


def test_never_writes_shared_files():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _isolate(tmp)
        shared = {
            tmp / "strategy_config.json",
            tmp / "history_windows.json",
            tmp / "learning_log.json",
            tmp / "state.json",
            tmp / "live_private.json",
            tmp / "live.json",
            tmp / "data.json",
            tmp / "learning.json",
        }
        # Place dummy shared files that must stay untouched.
        for p in shared:
            p.write_text('{"keep": true}\n')
        LS.step_from_v1(_v1_fill(NOW), [], NOW)
        LL.maybe_promote(NOW)
        for p in shared:
            assert p.read_text() == '{"keep": true}\n', p
        assert LS.BOOK_PATH.exists()
        assert LS.PUBLISH_PATH.exists()
        assert LS.LEARNING_LOG_PATH.exists()
        # Only longshot_* / longshot.json were added besides the dummies.
        names = {p.name for p in tmp.iterdir()}
        assert names <= {p.name for p in shared} | {
            "longshot_book.json", "longshot_strategy.json",
            "longshot_learning_log.json", "longshot.json",
        }


def test_learner_promotes_better_unseen_setting():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _isolate(tmp)
        book = LS.default_book(NOW)
        # 10 settled trades: 7 cheap losses, 3 expensive wins in the unseen tail.
        # Under the default 40¢/$5 rule the cheap losses hurt; skipping long shots
        # (or raising the cutoff so they are skipped) should look better on the tail.
        trades = []
        start = NOW - timedelta(days=2)
        for i in range(7):
            t = start + timedelta(hours=i)
            trades.append({
                "status": "closed", "ticker": f"LOSE-{i}", "side": "yes",
                "entry_price": 0.32, "signal_price": 0.32, "total_in": 5.0,
                "contracts": 10, "pnl": -5.0, "pt_day": t.strftime("%Y-%m-%d"),
                "entry_time": t.strftime("%Y-%m-%dT%H:%M:%SZ"),
            })
        for i in range(3):
            t = start + timedelta(days=1, hours=i)
            trades.append({
                "status": "closed", "ticker": f"WIN-{i}", "side": "yes",
                "entry_price": 0.55, "signal_price": 0.55, "total_in": 15.0,
                "contracts": 20, "pnl": 12.0, "pt_day": t.strftime("%Y-%m-%d"),
                "entry_time": t.strftime("%Y-%m-%dT%H:%M:%SZ"),
            })
        book["trades"] = trades
        LS.save_book(book)
        LS.save_strategy(LS.default_strategy())
        result = LL.maybe_promote(NOW)
        assert result["n_settled"] == 10
        # Unseen 30% is the last 3 wins at 55¢ (not long shots under 40¢), so skip vs $5
        # may not differ on the tail alone. Build a tail of cheap losses instead.
        # Re-run with losses in the unseen window so skip beats taking $5 long shots.
        trades2 = []
        for i in range(7):
            t = start + timedelta(hours=i)
            trades2.append({
                "status": "closed", "ticker": f"WIN2-{i}", "side": "yes",
                "entry_price": 0.55, "signal_price": 0.55, "total_in": 15.0,
                "contracts": 20, "pnl": 5.0, "pt_day": t.strftime("%Y-%m-%d"),
                "entry_time": t.strftime("%Y-%m-%dT%H:%M:%SZ"),
            })
        for i in range(5):
            t = start + timedelta(days=1, hours=i)
            trades2.append({
                "status": "closed", "ticker": f"LOSE2-{i}", "side": "yes",
                "entry_price": 0.30, "signal_price": 0.30, "total_in": 5.0,
                "contracts": 10, "pnl": -5.0, "pt_day": t.strftime("%Y-%m-%d"),
                "entry_time": t.strftime("%Y-%m-%dT%H:%M:%SZ"),
            })
        book["trades"] = trades2
        LS.save_book(book)
        LS.save_strategy(LS.default_strategy())
        result = LL.maybe_promote(NOW)
        assert result["promoted"] is True, result
        assert result["promoted_to"]["skip_longshots"] is True


def test_learner_keeps_settings_without_enough_history():
    with tempfile.TemporaryDirectory() as d:
        _isolate(Path(d))
        LS.save_strategy(LS.default_strategy())
        result = LL.maybe_promote(NOW)
        assert result["promoted"] is False
        assert "only 0 settled" in result["reason"]
        st = LS.load_strategy()
        assert st["cutoff"] == 0.40
        assert st["longshot_stake"] == 5.0
        assert st["skip_longshots"] is False


if __name__ == "__main__":
    test_under_cutoff_uses_flat_five()
    test_at_or_above_cutoff_uses_ten_percent()
    test_skip_setting_passes_on_long_shots()
    test_does_not_mutate_v1_book()
    test_never_writes_shared_files()
    test_learner_promotes_better_unseen_setting()
    test_learner_keeps_settings_without_enough_history()
    print("All long-shot checks passed.")
