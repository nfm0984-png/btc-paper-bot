"""Offline tests for the real-money V2 trader. No network: Kalshi calls are mocked."""
import sys
from pathlib import Path as _P
sys.path.insert(0, str(_P(__file__).resolve().parents[1]))
import json, os, tempfile, unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import live_trader as L

NOW = datetime(2026, 12, 3, 19, 46, 0, tzinfo=timezone.utc)


def v2(ticker="KXBTC15M-26DEC031500-00", side="yes", price=0.52, stake=4.0, now=NOW):
    return {"position": {"ticker": ticker, "side": side, "entry_price": price, "stake": stake,
                         "entry_time": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "close_time": "2026-12-03T20:00:00Z"}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.gate = Path(self.tmp.name) / "gate.json"
        import hashlib
        salt = "00112233445566778899aabbccddeeff"
        self.gate.write_text(json.dumps({"salt": salt, "iters": 1000,
                                         "hash": hashlib.sha256(bytes.fromhex(salt) + b"\0" + b"testpass").hexdigest()}))
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization
        self.sk = Ed25519PrivateKey.generate()
        pem = self.sk.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
        self.env = mock.patch.dict(os.environ, {"KALSHI_SCANNER_PASSCODE": "testpass", "KALSHI_API_KEY_ID": "a952bcbe-ec3b-4b5b-b8f9-11dae589608c",
                                                "KALSHI_PRIVATE_KEY": pem.replace("\n", " "), "LIVE_TRADING": "off", "LIVE_DRY_RUN": ""})
        self.env.start()
        L._KEY = None
        self.p = [mock.patch.object(L, "LIVE_PATH", Path(self.tmp.name) / "live.json"), mock.patch.object(L, "PRIVATE_PATH", Path(self.tmp.name) / "priv" / "live_private.json"),
                  mock.patch.object(L, "GATE_PATH", self.gate)]
        for x in self.p:
            x.start()
        self.sent = []

    def tearDown(self):
        for x in self.p:
            x.stop()
        self.env.stop()
        L._KEY = None
        self.tmp.cleanup()

    def fake(self, balance=50.0, fill=None, settlements=None):
        def kreq(method, path, body=None, tries=4):
            if path == "/portfolio/balance":
                return 200, {"balance": int(balance * 100), "balance_dollars": "%.2f" % balance}, None
            if settlements is not None and path.startswith("/portfolio/settlements"):
                return 200, {"settlements": settlements, "cursor": ""}, None
            if settlements is not None and path.startswith("/portfolio/fills"):
                return 200, {"fills": [], "cursor": ""}, None
            if settlements is not None and path.startswith("/portfolio/positions"):
                return 200, {"market_positions": []}, None
            if method == "POST":
                self.sent.append(body)
                n = float(body["count"]) if fill is None else fill
                return 201, {"order_id": "o1", "fill_count": "%.2f" % n, "remaining_count": "0.00",
                             "average_fill_price": body["price"], "average_fee_paid": "0.0200"}, None
            if path.startswith("/portfolio/orders/"):
                b = self.sent[-1]
                n = float(b["count"]) if fill is None else fill
                return 200, {"order": {"status": "executed" if n else "canceled", "fill_count_fp": "%.2f" % n,
                                       "taker_fill_cost_dollars": "%.2f" % (n * 0.52), "taker_fees_dollars": "%.2f" % (0.02 * n)}}, None
            return 404, None, "not_found"
        return mock.patch.object(L, "kreq", side_effect=kreq)


class TestLive(Base):
    def test_off_builds_but_never_sends(self):
        with self.fake():
            L.step(v2(), NOW)
        st, ok = L.load_state()
        self.assertTrue(ok)
        self.assertEqual(self.sent, [])
        c = st["checks"][-1]
        self.assertEqual(c["action"], "WOULD_BUY")
        self.assertEqual(c["order"]["side"], "bid")
        self.assertEqual(c["order"]["time_in_force"], "immediate_or_cancel")
        self.assertGreaterEqual(c["total"], 15.0 - 1e-9)  # rounded up to at least the $15 (10% of $150) stake
        self.assertLess(c["total"], 15.0 + 1.0)           # at most one extra contract past the stake

    def test_ledger_is_encrypted(self):
        with self.fake():
            L.step(v2(), NOW)
        raw = json.loads(L.LIVE_PATH.read_text())
        self.assertEqual(raw["enc"], 1)
        self.assertNotIn("KXBTC15M", L.LIVE_PATH.read_text())

    def test_on_sends_one_ioc_limit_per_window(self):
        os.environ["LIVE_TRADING"] = "on"
        # Seed +$6 on the bot ledger (and matching account settlements so account sync does
        # not overwrite that profit with $0) so the No-side fill path is exercised cleanly.
        win = {"ticker": "KXBTC15M-26DEC031400-00", "market_result": "yes", "settled_time": "2026-12-03T19:15:05Z",
               "yes_count_fp": "20.00", "yes_total_cost_dollars": "10.00", "no_count_fp": "0", "no_total_cost_dollars": "0",
               "revenue_dollars": "16.00", "fee_cost": "0.00"}
        st = L.new_state()
        st["trades"] = [{"ticker": "PRIOR", "side": "yes", "status": "settled", "pnl": 6.0, "pt_day": "2026-12-03", "total": 6}]
        L.save_state(st)
        with self.fake(settlements=[win]):
            L.step(v2(price=0.40, side="no", stake=8.0), NOW)
            L.step(v2(price=0.40, side="no", stake=8.0), NOW)  # same window again
        self.assertEqual(len(self.sent), 1)
        o = self.sent[0]
        self.assertEqual(o["side"], "ask")          # long NO
        self.assertEqual(o["price"], "0.5700")     # YES-leg price = 1 - (0.40 + 3c tolerance)
        st, _ = L.load_state()
        self.assertEqual(st["checks"][-1]["action"], "SKIP")
        t = [x for x in st["trades"] if x.get("ticker") != "PRIOR"][0]
        self.assertGreaterEqual(t["planned_total"], 15.60 - 1e-9)  # 10% of $156, rounded up to at least the stake
        self.assertLess(t["planned_total"], 15.60 + 1.0)

    def test_dry_run_never_sends_even_when_on(self):
        os.environ["LIVE_TRADING"] = "on"
        os.environ["LIVE_DRY_RUN"] = "1"
        with self.fake():
            L.step(v2(), NOW)
        self.assertEqual(self.sent, [])

    def test_daily_stop_and_bankroll(self):
        os.environ["LIVE_TRADING"] = "on"
        st = L.new_state()
        st["trades"] = [{"ticker": "X%d" % i, "side": "yes", "status": "settled", "pnl": -15.0, "pt_day": "2026-12-03", "total": 15} for i in range(2)]
        L.save_state(st)
        with self.fake():
            L.step(v2(), NOW)
        st, _ = L.load_state()
        self.assertEqual(self.sent, [])
        # After -$30, bankroll is $120 so the 20% stop is $24; -$30 hits it.
        self.assertIn("daily $24 loss stop", st["checks"][-1]["reason"])
        self.assertTrue(st["daily_stop"]["hit"])

    def test_worst_case_blocks_before_stop(self):
        os.environ["LIVE_TRADING"] = "on"
        st = L.new_state()
        # -$16 today on a $150 bankroll: stake $15, stop $30, worst case -31 passes the stop.
        # (A prior-day +$16 keeps all-time realized at 0 so the stop stays $30.)
        st["trades"] = [
            {"ticker": "OLD", "side": "yes", "status": "settled", "pnl": 16.0, "pt_day": "2026-12-02", "total": 15},
            {"ticker": "A", "side": "yes", "status": "settled", "pnl": -16.0, "pt_day": "2026-12-03", "total": 16},
        ]
        L.save_state(st)
        with self.fake():
            L.step(v2(stake=8.0), NOW)
        self.assertEqual(self.sent, [])
        st, _ = L.load_state()
        self.assertIn("worst case would pass today's $30 loss stop", st["checks"][-1]["reason"])

    def test_flat_day_allows_percent_tickets(self):
        """Dec 5, 2026 (Noel): a flat $150 day stakes $15 (10%) and stays inside the $30 (20%) stop."""
        os.environ["LIVE_TRADING"] = "on"
        for ticker, stake in (("KXBTC15M-26DEC031500-00", 8.0), ("KXBTC15M-26DEC031515-00", 4.0)):
            # Fresh ledger: a single $15 ticket from a flat day must still go out.
            # Two open ~$15 tickets worst-case $30, which equals (does not pass) the stop.
            L.save_state(L.new_state())
            self.sent.clear()
            with self.fake():
                L.step(v2(ticker=ticker, stake=stake), NOW)
            self.assertEqual(len(self.sent), 1, self.sent)
            st, _ = L.load_state()
            t = st["trades"][0]
            self.assertGreaterEqual(t["planned_total"], 15.0 - 1e-9)
            self.assertLess(t["planned_total"], 15.0 + 1.0)

    def test_balance_too_low(self):
        os.environ["LIVE_TRADING"] = "on"
        with self.fake(balance=2.0):
            L.step(v2(), NOW)
        self.assertEqual(self.sent, [])

    def test_bankroll_cap(self):
        os.environ["LIVE_TRADING"] = "on"
        st = L.new_state()
        # $146 already open from a prior day: available $4 is under the $5 floor.
        st["trades"] = [{"ticker": "B", "side": "yes", "status": "filled", "total": 146.0, "pt_day": "2026-12-01", "order_id": None}]
        L.save_state(st)
        with self.fake():
            L.step(v2(), NOW)
        self.assertEqual(self.sent, [])
        st, _ = L.load_state()
        self.assertIn("bankroll cap", st["checks"][-1]["reason"])

    def test_settlement_pnl(self):
        os.environ["LIVE_TRADING"] = "on"
        with self.fake():
            L.step(v2(price=0.52, side="yes"), NOW)
            with mock.patch.object(L, "public_market", return_value={"status": "finalized", "result": "yes"}):
                L.step({}, NOW)
                L.step({}, NOW)
        st, _ = L.load_state()
        t = st["trades"][0]
        self.assertEqual(t["status"], "settled")
        self.assertAlmostEqual(t["pnl"], round(t["fill_count"] - t["total"], 2))
        self.assertEqual(st["totals"]["wins"], 1)

    def test_signature_verifies(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey  # noqa: F401
        import base64
        h = L._sign("POST", "/portfolio/events/orders")
        msg = (h["KALSHI-ACCESS-TIMESTAMP"] + "POST/trade-api/v2/portfolio/events/orders").encode()
        self.sk.public_key().verify(base64.b64decode(h["KALSHI-ACCESS-SIGNATURE"]), msg)  # raises if bad

    def test_bad_key_id_blocks(self):
        os.environ["LIVE_TRADING"] = "on"
        os.environ["KALSHI_API_KEY_ID"] = os.environ["KALSHI_PRIVATE_KEY"]
        with self.fake():
            L.step(v2(), NOW)
        self.assertEqual(self.sent, [])

    def test_sizing_bounds(self):
        for p in (0.06, 0.2, 0.35, 0.5, 0.72, 0.9):
            for target in (5.0, 15.0, 50.0):
                s = L.size(p, target)
                if s:
                    self.assertGreaterEqual(s[1], 5.0 - 1e-9)
                    self.assertLessEqual(s[1], target + 1.0 + 1e-9)

    def test_account_sync_and_account_stop(self):
        os.environ["LIVE_TRADING"] = "on"
        def kreq(method, path, body=None, tries=4):
            if path == "/portfolio/balance":
                return 200, {"balance": 4000, "balance_dollars": "40.00"}, None
            if path.startswith("/portfolio/settlements"):
                return 200, {"settlements": [
                    {"ticker": "KXBTC15M-26DEC031400-00", "market_result": "no", "settled_time": "2026-12-03T19:15:05Z",
                     "yes_count_fp": "20.00", "yes_total_cost_dollars": "32.00", "no_count_fp": "0", "no_total_cost_dollars": "0",
                     "revenue_dollars": "0", "fee_cost": "0.40"},
                    {"ticker": "KXNBA-X", "market_result": "yes", "settled_time": "2026-12-03T19:00:00Z", "revenue_dollars": "5"}], "cursor": ""}, None
            if path.startswith("/portfolio/fills"):
                return 200, {"fills": [{"fill_id": "f1", "ticker": "KXBTC15M-26DEC031400-00", "outcome_side": "yes", "action": "buy",
                                        "count_fp": "20.00", "yes_price_dollars": "0.55", "no_price_dollars": "0.45", "fee_cost": "0.40",
                                        "created_time": "2026-12-03T19:01:00Z", "order_id": "zz"}], "cursor": ""}, None
            if path.startswith("/portfolio/positions"):
                return 200, {"market_positions": [{"ticker": "KXBTC15M-26DEC031500-00", "position_fp": "-6.00", "market_exposure_dollars": "2.70"}]}, None
            self.sent.append(body)
            return 201, {"order_id": "o", "fill_count": "0.00"}, None
        with mock.patch.object(L, "kreq", side_effect=kreq), mock.patch.object(L, "public_market", return_value={"no_bid_dollars": "0.50", "title": "t"}):
            L.step(v2(), NOW)
        st, _ = L.load_state()
        # The PUBLISHED copy must not carry all-time account BTC fields (stale JS used to render them) ...
        pub = L._read_enc(L.LIVE_PATH)
        for k in ("summary", "fills", "settlements"):
            self.assertNotIn(k, pub["account"])
        # ... while the private working ledger keeps them.
        self.assertIn("settlements", st["account"])
        self.assertIn("fills", st["account"])
        self.assertEqual(st["risk"]["account_pnl_today"], -32.40)
        self.assertEqual(self.sent, [])                       # account lost $32.40 today -> stop (20% of $150 is $30)
        self.assertTrue(st["daily_stop"]["hit"])


class TestFillsAndLedger(Base):
    def test_limit_is_signal_plus_3c_and_rounds_up_to_stake(self):
        os.environ["LIVE_TRADING"] = "on"
        with self.fake(fill=0):
            L.step(v2(price=0.62, stake=4.0), NOW)
        o = self.sent[0]
        self.assertEqual(o["side"], "bid")
        self.assertEqual(o["price"], "0.6500")                    # 62c + 3c
        self.assertEqual(o["time_in_force"], "immediate_or_cancel")
        n = int(o["count"])
        worst = round(n * 0.65 + L.taker_fee(n, 0.65), 2)
        self.assertGreaterEqual(worst, 15.0 - 1e-9)               # rounded up to at least the $15 stake at the NEW limit
        self.assertEqual(L.size_at_limit(0.65, 15.0)[0], n)
        self.assertEqual(n, 23)                                   # 22 would cost under $15 at the limit -> under the stake
        # one fewer contract must still be under the stake
        self.assertLess(round(22 * 0.65 + L.taker_fee(22, 0.65), 2), 15.0)

    def test_limit_cap_99c_and_big_tier(self):
        self.assertEqual(L.limit_price(0.95), 0.98)
        self.assertEqual(L.limit_price(0.985), 0.99)
        self.assertEqual(L.limit_price(0.99), 0.99)
        for px in (0.35, 0.5, 0.62, 0.75, 0.93):
            lp = L.limit_price(px)
            for target in (5.0, 15.0, 50.0):
                s = L.size_at_limit(lp, target)
                if s:
                    self.assertGreaterEqual(s[1], target - 1e-9)
                    if s[0] > 1:
                        prev = round((s[0] - 1) * lp + L.taker_fee(s[0] - 1, lp), 2)
                        self.assertLess(prev, target)

    def test_no_side_limit(self):
        os.environ["LIVE_TRADING"] = "on"
        win = {"ticker": "KXBTC15M-26DEC031400-00", "market_result": "yes", "settled_time": "2026-12-03T19:15:05Z",
               "yes_count_fp": "20.00", "yes_total_cost_dollars": "10.00", "no_count_fp": "0", "no_total_cost_dollars": "0",
               "revenue_dollars": "16.00", "fee_cost": "0.00"}
        st = L.new_state()
        st["trades"] = [{"ticker": "PRIOR", "side": "yes", "status": "settled", "pnl": 6.0, "pt_day": "2026-12-03", "total": 6}]
        L.save_state(st)
        with self.fake(fill=0, settlements=[win]):
            L.step(v2(price=0.45, side="no", stake=8.0), NOW)
        o = self.sent[0]
        self.assertEqual(o["side"], "ask")
        self.assertEqual(o["price"], "0.5200")                    # NO cost 48c -> YES leg 52c
        n = int(o["count"])
        tot = round(n * 0.48 + L.taker_fee(n, 0.48), 2)
        self.assertGreaterEqual(tot, 15.60 - 1e-9)                # 10% of $156, rounded up at the 48c NO limit
        self.assertLess(round((n - 1) * 0.48 + L.taker_fee(n - 1, 0.48), 2), 15.60)

    def test_unfilled_recorded_and_not_counted(self):
        os.environ["LIVE_TRADING"] = "on"
        with self.fake(fill=0):
            L.step(v2(price=0.62), NOW)
        st, _ = L.load_state()
        t = st["trades"][0]
        self.assertEqual(t["status"], "unfilled")
        self.assertEqual(t["fill_count"], 0)
        self.assertEqual(t["limit_price"], 0.65)
        self.assertEqual(st["checks"][-1]["action"], "NO_FILL")
        self.assertEqual(st["totals"]["open_risk"], 0)
        self.assertEqual((st["totals"]["wins"], st["totals"]["losses"]), (0, 0))

    def test_filled_response(self):
        os.environ["LIVE_TRADING"] = "on"
        with self.fake():
            L.step(v2(price=0.50), NOW)
        st, _ = L.load_state()
        t = st["trades"][0]
        self.assertEqual(t["status"], "sent")
        self.assertGreater(t["fill_count"], 0)
        self.assertEqual(st["checks"][-1]["action"], "BUY")
        self.assertGreaterEqual(t["planned_total"], 15.0 - 1e-9)  # rounded up to at least the $15 stake
        self.assertLess(t["planned_total"], 15.0 + 1.0)

    def test_stripped_ledger_reload_does_not_break_sync(self):
        """Regression: a stripped ledger (no settlements/fills) used to raise KeyError in sync_account every tick."""
        os.environ["LIVE_TRADING"] = "on"
        st = L.new_state()
        st["account"] = {"ok": True, "at": "x", "open": []}       # exactly what the old published copy looked like
        L._write_enc(L.LIVE_PATH, st)                              # only the published file exists (migration path)
        calls = []
        def kreq(method, path, body=None, tries=4):
            calls.append(path)
            if path == "/portfolio/balance":
                return 200, {"balance": 5000, "balance_dollars": "50.00"}, None
            if path.startswith("/portfolio/settlements"):
                return 200, {"settlements": [{"ticker": "KXBTC15M-26DEC031400-00", "market_result": "yes", "settled_time": "2026-12-03T19:15:05Z",
                     "yes_count_fp": "5", "yes_total_cost_dollars": "2.5", "no_count_fp": "0", "no_total_cost_dollars": "0",
                     "revenue_dollars": "5", "fee_cost": "0.1"}], "cursor": ""}, None
            if path.startswith("/portfolio/fills"):
                return 200, {"fills": [], "cursor": ""}, None
            if path.startswith("/portfolio/positions"):
                return 200, {"market_positions": []}, None
            return 201, {"order_id": "o", "fill_count": "0.00"}, None
        with mock.patch.object(L, "kreq", side_effect=kreq):
            L.step(v2(), NOW)
        st2, ok = L.load_state()
        self.assertTrue(ok)
        self.assertFalse([c for c in st2["checks"] if c["action"] == "ERROR"], st2["checks"])
        self.assertTrue(L.PRIVATE_PATH.exists())
        priv = L._read_enc(L.PRIVATE_PATH)
        self.assertEqual(len(priv["account"]["settlements"]), 1)   # full ledger kept privately
        # second tick loads from the PRIVATE file and still works
        with mock.patch.object(L, "kreq", side_effect=kreq):
            L.step(v2(ticker="KXBTC15M-26DEC031515-15"), NOW.replace(minute=51))
        st3, _ = L.load_state()
        self.assertFalse([c for c in st3["checks"][-2:] if c["action"] == "ERROR"])
        self.assertEqual(len(st3["account"]["settlements"]), 1)

    def test_both_ledgers_encrypted(self):
        with self.fake():
            L.step(v2(), NOW)
        for p in (L.LIVE_PATH, L.PRIVATE_PATH):
            self.assertEqual(json.loads(p.read_text())["enc"], 1)
            self.assertNotIn("KXBTC15M", p.read_text())

    def test_target_stake_and_scaled_stop(self):
        self.assertEqual(L.target_stake(realized=0), 15.00)
        self.assertEqual(L.target_stake(realized=10), 16.00)
        self.assertEqual(L.target_stake(realized=-110), 5.00)     # 10% of $40 = $4 -> $5 floor
        self.assertEqual(L.target_stake(realized=450), 50.00)     # 10% of $600 = $60 -> $50 max
        self.assertEqual(L.target_stake(realized=0, open_risk=142), 8.00)
        self.assertIsNone(L.target_stake(realized=0, open_risk=146))
        self.assertEqual(L.daily_stop_limit(realized=0), 30.00)
        self.assertEqual(L.daily_stop_limit(realized=10), 32.00)
        self.assertEqual(L.daily_stop_limit(realized=-110), 10.00)  # 20% of $40 = $8 -> $10 floor
        self.assertEqual(L.daily_stop_limit(realized=450), 100.00)  # 20% of $600 = $120 -> $100 max

    def test_learner_cannot_touch_tolerance(self):

        import re
        src = (Path(__file__).resolve().parent.parent / "learn.py").read_text()
        self.assertNotIn("live_trader", src)
        self.assertNotIn("FILL_TOLERANCE", src)
        self.assertEqual(L.FILL_TOLERANCE, 0.03)
        self.assertEqual((L.BANKROLL_START, L.STAKE_PCT, L.STAKE_MIN, L.STAKE_MAX, L.STOP_PCT, L.STOP_MIN, L.STOP_MAX), (150.0, 0.10, 5.0, 50.0, 0.20, 10.0, 100.0))
        self.assertEqual(L.target_stake(), 15.0)
        self.assertEqual(L.daily_stop_limit(), 30.0)

    def test_display_baseline_does_not_change_trading_cap(self):
        """Reset of the 'Since live start' baseline is display-only; the $150 cap and other limits stay put."""
        with self.fake():
            L.step(v2(), NOW)
        st, _ = L.load_state()
        self.assertEqual(st["start_balance"], L.DISPLAY_START_BALANCE)
        self.assertEqual(st["start_at_pt"], L.DISPLAY_START_AT_PT)
        self.assertEqual(st["totals"]["bankroll"], 150.0)         # trading cap is $150 at $0 bot P&L
        self.assertEqual(st["limits"]["bankroll_start"], 150.0)
        self.assertEqual(st["limits"]["daily_loss_stop"], 30.0)
        self.assertEqual(st["limits"]["stake"], 15.0)
        self.assertEqual(st["limits"]["stake_pct"], 0.10)
        self.assertEqual(st["limits"]["stop_pct"], 0.20)
        self.assertEqual(st["limits"]["fill_tolerance"], 0.03)
        pub = L._read_enc(L.LIVE_PATH)
        self.assertEqual(pub["start_balance"], L.DISPLAY_START_BALANCE)
        self.assertEqual(L.DISPLAY_START_BALANCE, 50.00)          # display baseline left at $50
        self.assertNotIn("balance", pub)  # whole-account Kalshi total is not published

    def test_public_state_omits_whole_account_balance(self):
        st = L.new_state()
        st["balance"] = 53.01
        st["balance_at"] = "2026-12-03T23:18:00Z"
        st["crypto_pot"] = 1.00
        st["crypto_pot_at"] = "2026-12-03T23:18:00Z"
        st["start_balance"] = 50.00
        st["totals"] = {"realized": 0.0, "bankroll": 50.0, "wins": 0, "losses": 0,
                        "open_risk": 0.0, "realized_today": 0.0, "open_today": 0.0}
        pub = L.public_state(st)
        self.assertNotIn("balance", pub)
        self.assertEqual(pub["crypto_pot"], 1.00)
        self.assertEqual(pub["start_balance"], 50.00)
        self.assertEqual(st["balance"], 53.01)  # private ledger unchanged

    def test_crypto_pot_parsed_from_breakdown_display_only(self):
        """Exchange index 2 is published for the Live tab; trading still uses the all-index balance."""
        st = L.new_state()
        def kreq(method, path, body=None, tries=4):
            self.assertEqual(path, "/portfolio/balance")
            return 200, {"balance": 5301, "balance_dollars": "53.01", "balance_breakdown": [
                {"exchange_index": 0, "balance": "14.99"},
                {"exchange_index": 1, "balance": "35.86"},
                {"exchange_index": 2, "balance": "0.00"},
                {"exchange_index": 3, "balance": "2.16"},
            ]}, None
        with mock.patch.object(L, "kreq", side_effect=kreq):
            bal = L.refresh_balance(st, NOW)
        self.assertEqual(bal, 53.01)
        self.assertEqual(st["balance"], 53.01)
        self.assertEqual(st["crypto_pot"], 0.00)
        pub = L.public_state(st)
        self.assertNotIn("balance", pub)
        self.assertEqual(pub["crypto_pot"], 0.00)
        self.assertEqual(L.CRYPTO_EXCHANGE_INDEX, 2)


    def test_early_sell_pnl(self):
        """A manual early sale is booked at the real sale P&L, not held-to-expiry settlement."""
        ticker = "KXBTC15M-26DEC041400-00"
        t = {"ticker": ticker, "side": "no", "status": "filled", "signal_price": 0.53,
             "fill_count": 8.0, "cost": 4.4, "fee": 0.14, "total": 4.54, "order_id": "bot-order",
             "placed_at": "2026-12-04T18:47:20Z", "pt_day": "2026-12-04", "contracts": 8}
        fills = [
            {"ticker": ticker, "side": "no", "action": "sell", "count": 8.0, "price": 0.55,
             "fee": 0.1386, "time": "2026-12-04T18:47:57Z", "order_id": "bot-order"},
            {"ticker": ticker, "side": "yes", "action": "sell", "count": 8.0, "price": 0.01,
             "fee": 0.0056, "time": "2026-12-04T18:55:46Z", "order_id": "manual-sell"},
        ]
        # Effective sale: 8 NO at 99¢, minus sale fee, minus bot cost 8*0.55+0.1386.
        expected = round(8 * 0.99 - 0.0056 - (8 * 0.55 + 0.1386), 2)
        self.assertAlmostEqual(expected, 3.38, places=2)
        # Held to expiry on the winning side would have been $3.46; the sale is a few cents less.
        held = round(8.0 - 4.54, 2)
        self.assertAlmostEqual(held, 3.46, places=2)
        L.grade_trade(t, "no", fills, NOW)
        self.assertEqual(t["status"], "settled")
        self.assertTrue(t["closed_early"])
        self.assertAlmostEqual(t["pnl"], expected, places=2)
        self.assertAlmostEqual(t["sold_price"], 0.99, places=4)
        self.assertEqual(t["sold_count"], 8.0)
        self.assertEqual(t["held_count"], 0.0)
        self.assertTrue(t["won"])
        # Real P&L still counts as a win if the market later settles against the bot's side.
        t2 = dict(t)
        t2.update({"status": "filled", "pnl": None, "won": None, "closed_early": None, "result": None})
        L.grade_trade(t2, "yes", fills, NOW)
        self.assertTrue(t2["closed_early"])
        self.assertAlmostEqual(t2["pnl"], expected, places=2)
        self.assertTrue(t2["won"])
        st = {"trades": [t]}
        tt = L.totals(st, "2026-12-04")
        self.assertAlmostEqual(tt["realized_today"], expected, places=2)
        self.assertEqual(tt["wins"], 1)
        self.assertEqual(tt["losses"], 0)
        self.assertFalse(L.daily_stopped(tt))
        # Repair path: a trade already graded as a full hold is corrected on the next reconcile.
        wrong = {"ticker": ticker, "side": "no", "status": "settled", "signal_price": 0.53,
                 "fill_count": 8.0, "cost": 4.4, "fee": 0.14, "total": 4.54, "pnl": 3.46,
                 "won": True, "result": "no", "payout": 8.0, "order_id": "bot-order",
                 "placed_at": "2026-12-04T18:47:20Z", "pt_day": "2026-12-04",
                 "settled_at": "2026-12-04T19:02:21Z", "contracts": 8}
        st2 = L.new_state()
        st2["trades"] = [wrong]
        st2["account"] = {"fills": {"open": fills[0], "close": fills[1]}}
        with mock.patch.object(L, "kreq", return_value=(404, None, "not_found")):
            L.reconcile(st2, NOW)
        fixed = st2["trades"][0]
        self.assertTrue(fixed["closed_early"])
        self.assertAlmostEqual(fixed["pnl"], expected, places=2)
        self.assertEqual(fixed["settled_at"], "2026-12-04T19:02:21Z")

    def test_settle_pnl_credits_matched_pairs(self):
        """Both-side (early-close) settlements with revenue 0 still get the $1/pair payout."""
        x = {"ticker": "KXBTC15M-26DEC041400-00", "market_result": "no",
             "yes_count_fp": "8.00", "no_count_fp": "8.00",
             "yes_total_cost_dollars": "0.08", "no_total_cost_dollars": "4.40",
             "revenue_dollars": "0", "fee_cost": "0.1442"}
        pnl, rev, cost = L.settle_pnl(x)
        self.assertAlmostEqual(rev, 8.0, places=2)
        self.assertAlmostEqual(cost, 4.48, places=2)
        self.assertAlmostEqual(pnl, 3.38, places=2)
        # One-sided loss is unchanged (no implied extra revenue).
        loss = {"market_result": "yes", "yes_count_fp": "0", "no_count_fp": "7.00",
                "yes_total_cost_dollars": "0", "no_total_cost_dollars": "4.13",
                "revenue_dollars": "0", "fee_cost": "0.1186"}
        pnl2, rev2, _ = L.settle_pnl(loss)
        self.assertEqual(rev2, 0)
        self.assertAlmostEqual(pnl2, -4.25, places=2)


if __name__ == "__main__":
    unittest.main()
