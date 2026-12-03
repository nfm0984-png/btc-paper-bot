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
        self.p = [mock.patch.object(L, "LIVE_PATH", Path(self.tmp.name) / "live.json"), mock.patch.object(L, "GATE_PATH", self.gate)]
        for x in self.p:
            x.start()
        self.sent = []

    def tearDown(self):
        for x in self.p:
            x.stop()
        self.env.stop()
        L._KEY = None
        self.tmp.cleanup()

    def fake(self, balance=50.0, fill=None):
        def kreq(method, path, body=None, tries=4):
            if path == "/portfolio/balance":
                return 200, {"balance": int(balance * 100), "balance_dollars": "%.2f" % balance}, None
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
        self.assertTrue(3.0 - 1e-9 <= c["total"] <= 6.0 + 1e-9)

    def test_ledger_is_encrypted(self):
        with self.fake():
            L.step(v2(), NOW)
        raw = json.loads(L.LIVE_PATH.read_text())
        self.assertEqual(raw["enc"], 1)
        self.assertNotIn("KXBTC15M", L.LIVE_PATH.read_text())

    def test_on_sends_one_ioc_limit_per_window(self):
        os.environ["LIVE_TRADING"] = "on"
        with self.fake():
            L.step(v2(price=0.40, side="no", stake=8.0), NOW)
            L.step(v2(price=0.40, side="no", stake=8.0), NOW)  # same window again
        self.assertEqual(len(self.sent), 1)
        o = self.sent[0]
        self.assertEqual(o["side"], "ask")          # long NO
        self.assertEqual(o["price"], "0.6000")     # YES-leg price = 1 - 0.40
        st, _ = L.load_state()
        self.assertEqual(st["checks"][-1]["action"], "SKIP")
        t = st["trades"][0]
        self.assertLessEqual(t["planned_total"], 6.0 + 1e-9)
        self.assertGreaterEqual(t["planned_total"], 3.0 - 1e-9)

    def test_dry_run_never_sends_even_when_on(self):
        os.environ["LIVE_TRADING"] = "on"
        os.environ["LIVE_DRY_RUN"] = "1"
        with self.fake():
            L.step(v2(), NOW)
        self.assertEqual(self.sent, [])

    def test_daily_stop_and_bankroll(self):
        os.environ["LIVE_TRADING"] = "on"
        st = L.new_state()
        st["trades"] = [{"ticker": "X%d" % i, "side": "yes", "status": "settled", "pnl": -5.0, "pt_day": "2026-12-03", "total": 5} for i in range(2)]
        L.save_state(st)
        with self.fake():
            L.step(v2(), NOW)
        st, _ = L.load_state()
        self.assertEqual(self.sent, [])
        self.assertIn("daily $10 loss stop", st["checks"][-1]["reason"])
        self.assertTrue(st["daily_stop"]["hit"])

    def test_worst_case_blocks_before_stop(self):
        os.environ["LIVE_TRADING"] = "on"
        st = L.new_state()
        st["trades"] = [{"ticker": "A", "side": "yes", "status": "settled", "pnl": -6.0, "pt_day": "2026-12-03", "total": 6}]
        L.save_state(st)
        with self.fake():
            L.step(v2(stake=8.0), NOW)  # $6 ticket could take today to -12
        self.assertEqual(self.sent, [])

    def test_balance_too_low(self):
        os.environ["LIVE_TRADING"] = "on"
        with self.fake(balance=2.0):
            L.step(v2(), NOW)
        self.assertEqual(self.sent, [])

    def test_bankroll_cap(self):
        os.environ["LIVE_TRADING"] = "on"
        st = L.new_state()
        st["trades"] = [{"ticker": "B%d" % i, "side": "yes", "status": "filled", "total": 6.0, "pt_day": "2026-12-01", "order_id": None} for i in range(8)]
        L.save_state(st)
        with self.fake():
            L.step(v2(), NOW)   # 48 open + 3 > 50
        self.assertEqual(self.sent, [])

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
            for tier in (3.0, 6.0):
                s = L.size(p, tier)
                if s:
                    self.assertGreaterEqual(s[1], 3.0 - 1e-9)
                    self.assertLessEqual(s[1], 6.0 + 1e-9)

    def test_account_sync_and_account_stop(self):
        os.environ["LIVE_TRADING"] = "on"
        def kreq(method, path, body=None, tries=4):
            if path == "/portfolio/balance":
                return 200, {"balance": 4000, "balance_dollars": "40.00"}, None
            if path.startswith("/portfolio/settlements"):
                return 200, {"settlements": [
                    {"ticker": "KXBTC15M-26DEC031400-00", "market_result": "no", "settled_time": "2026-12-03T19:15:05Z",
                     "yes_count_fp": "20.00", "yes_total_cost_dollars": "11.00", "no_count_fp": "0", "no_total_cost_dollars": "0",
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
        a = st["account"]
        # Historic all-time account BTC fields must not be persisted (stale JS used to render them).
        self.assertNotIn("summary", a)
        self.assertNotIn("fills", a)
        self.assertNotIn("settlements", a)
        self.assertEqual(st["risk"]["account_pnl_today"], -11.40)
        self.assertEqual(self.sent, [])                       # account lost $11.40 today -> stop
        self.assertTrue(st["daily_stop"]["hit"])


if __name__ == "__main__":
    unittest.main()
