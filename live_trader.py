"""Real-money Version 2 trader for Kalshi KXBTC15M (Noel's $150 live bankroll).

Mirrors the Version 2 (Strict Rules) PAPER entry: when the paper V2 book opens a ticket this tick, this module
may send ONE matching limit order (immediate-or-cancel, at most FILL_TOLERANCE above the V2 signal price) to Kalshi.

Safety (all hard-coded here; the hourly learner never reads or writes these):
  * Kill switch: orders go out only when env LIVE_TRADING == "on" (GitHub repo variable). Anything else = OFF.
  * LIVE_DRY_RUN=1 builds + signs the order but never sends it.
  * Bankroll $150: open risk + new ticket never exceeds $150 + realized P&L; live Kalshi balance checked first.
  * Stake is 10% of current bankroll (BANKROLL_START + realized P&L), rounded to cents, floor $5, hard max $50,
    never above available. No press, no doubling.
  * One entry attempt per 15-minute window. Daily loss stop is 20% of current bankroll, min $10, max $100
    (at $150 that is $30). Worst case incl. open tickets is blocked if it would pass the stop.
  * Limit IOC orders only (no resting orders, no market sweeps). Backs off on 429.
Secrets (KALSHI_API_KEY_ID, KALSHI_PRIVATE_KEY, KALSHI_SCANNER_PASSCODE) are read from env and never printed.
The full ledger is AES-GCM encrypted in data/live_private.json; a stripped copy for the dashboard is encrypted in docs/live.json
(same passcode gate as Noel's other dashboards).
Fill tolerance: the limit is the V2 signal price + 3c (cap 99c); contracts are sized at that limit and rounded up so the worst-case cost is at least the target stake.
"""
from __future__ import annotations

import base64, hashlib, json, math, os, re, secrets, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
LIVE_PATH = ROOT / "docs" / "live.json"          # PUBLISHED, stripped copy (encrypted) for the dashboard
PRIVATE_PATH = ROOT / "data" / "live_private.json"  # FULL working ledger (encrypted); not under docs/, so not published
GATE_PATH = ROOT / "docs" / "live_gate.json"
PT = ZoneInfo("America/Los_Angeles")

# ---- live risk limits (NOT learnable; learn.py never touches this file) ----
# Dec 5, 2026 (Noel): $150 cap, 10% of bankroll ($5 floor, $50 max), 20% daily stop ($10–$100)
BANKROLL_START = 150.00         # trading cap (open risk + new ticket); NOT the dashboard baseline
STAKE_PCT = 0.10
STAKE_MIN = 5.00                # floor per bet
STAKE_MAX = 50.00               # hard max per bet
# At-start ticket (10% of $150). Live sizing uses target_stake(); these are display fallbacks only.
STAKE_SMALL = 15.00
STAKE_BIG = 15.00
V2_BIG_TIER = 8.00              # V2 paper "edge >= 8c" tier; live sizing no longer uses this
STOP_PCT = 0.20
STOP_MIN = 10.00
STOP_MAX = 100.00
DAILY_LOSS_STOP = 30.00         # at-start stop (20% of $150); live stop uses daily_stop_limit()
FEE_RATE = 0.07
MIN_PRICE = 0.05
MAX_PRICE = 0.95
FILL_TOLERANCE = 0.03       # Dec 4, 2026 (Noel): limit = signal + 3c, capped at 99c. Hard-coded, NOT learnable.
MAX_LIMIT = 0.99

# Display-only tracker baseline. Dec 3, 3:11 PM PT reset; Noel then set the start to exactly $50.00.
# The Live tab shows bot bankroll from this display start + the bot's own settled P&L — never the whole-account Kalshi total.
# Does not change the $150 trading cap, 10% / $5–$50 stakes, 20% / $10–$100 daily stop, +3c tolerance, or signal logic.
DISPLAY_START_BALANCE = 50.00
DISPLAY_START_AT = "2026-12-03T23:11:00Z"
DISPLAY_START_AT_PT = "Dec 3, 3:11 PM PT"
CRYPTO_EXCHANGE_INDEX = 2   # Kalshi "Crypto & Commodities" pot (display-only; trading still uses the all-index balance)

API = os.environ.get("KALSHI_API_BASE", "https://api.elections.kalshi.com/trade-api/v2").rstrip("/")
UA = "btc-paper-bot-live/1.0"


def _now():
    return datetime.now(timezone.utc)


def _iso(d):
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pt(d):
    return d.astimezone(PT).strftime("%b %-d, %-I:%M %p PT")


def _f(x, d=None):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def mode():
    return "on" if (os.environ.get("LIVE_TRADING") or "").strip().lower() == "on" else "off"


def dry_run():
    return (os.environ.get("LIVE_DRY_RUN") or "").strip() in ("1", "true", "yes")


# ------------------------------------------------------------------ encryption (same gate as other dashboards)
def _gate():
    try:
        return json.loads(GATE_PATH.read_text())
    except Exception:
        return None


def _aes_key(gate):
    pw = (os.environ.get("KALSHI_SCANNER_PASSCODE") or "").encode()
    if not pw or not gate:
        return None
    salt = bytes.fromhex(gate["salt"])
    if not secrets.compare_digest(hashlib.sha256(salt + b"\0" + pw).hexdigest(), gate.get("hash") or ""):
        return None
    return hashlib.pbkdf2_hmac("sha256", pw, salt, int(gate.get("iters") or 100000), dklen=32)


def _read_enc(path):
    raw = json.loads(path.read_text())
    if raw.get("enc") != 1:
        return raw
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    key = _aes_key(_gate())
    if not key:
        raise ValueError("no key")
    plain = AESGCM(key).decrypt(base64.b64decode(raw["iv"]), base64.b64decode(raw["ct"]) + base64.b64decode(raw["tag"]), None)
    return json.loads(plain.decode())


def load_state():
    """Returns (state, ok). ok=False means an existing ledger could not be decrypted -> never trade.

    The FULL working ledger lives in data/live_private.json. If it does not exist yet (first run after the split)
    we migrate from the published docs/live.json; that copy is stripped, so sync_account rebuilds the rest.
    """
    for path in (PRIVATE_PATH, LIVE_PATH):
        if path.exists():
            try:
                return _read_enc(path), True
            except Exception:
                return None, False
    return new_state(), True


def public_state(st):
    """Copy of the ledger that is safe to encrypt onto the dashboard.

    Historic account-wide BTC settlements, fills, and all-time P&L/record are dropped
    so a stale cached Account-tab script cannot render pre-live history (e.g. -$46.13, 1–8).
    The whole-account Kalshi cash total (st["balance"]) is also dropped so the Live tab
    cannot show a figure like $53.01 that is not the bot's bankroll. The Crypto & Commodities
    pot (crypto_pot, exchange index 2) is kept because that is the only money the bot can trade.
    Today's account BTC P&L is kept only under risk.account_pnl_today for the daily stop.
    Trading limits and order logic are unchanged.
    """
    out = json.loads(json.dumps(st))
    acct = out.get("account") or {}
    summary = acct.get("summary") or {}
    day = (out.get("daily_stop") or {}).get("day")
    today = summary.get("pnl_today")
    if today is None:
        risk = out.get("risk") or {}
        if risk.get("day") == day:
            today = risk.get("account_pnl_today")
    out["risk"] = {"day": day, "account_pnl_today": today}
    out["account"] = {
        "ok": acct.get("ok"),
        "at": acct.get("at"),
        "open": [p for p in (acct.get("open") or []) if p.get("bot")],
    }
    out.pop("balance", None)
    return out


def _write_enc(path, obj):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    key = _aes_key(_gate())
    if not key:
        raise RuntimeError("live ledger passcode missing or wrong; refusing to write it unencrypted")
    iv = secrets.token_bytes(12)
    packed = AESGCM(key).encrypt(iv, json.dumps(obj, separators=(",", ":")).encode(), None)
    out = {"enc": 1, "v": 1, "iv": base64.b64encode(iv).decode(), "ct": base64.b64encode(packed[:-16]).decode(),
           "tag": base64.b64encode(packed[-16:]).decode()}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, separators=(",", ":")))
    tmp.replace(path)


def save_state(st):
    """Full ledger -> data/live_private.json (working state); stripped copy -> docs/live.json (dashboard)."""
    _write_enc(PRIVATE_PATH, st)
    _write_enc(LIVE_PATH, public_state(st))


def new_state():
    return {"bankroll_start": BANKROLL_START, "created_at": _iso(_now()), "trades": [], "checks": [],
            "balance": None, "balance_at": None, "crypto_pot": None, "crypto_pot_at": None, "auth": None}


# ------------------------------------------------------------------ signed Kalshi client
_KEY = None


def _private_key():
    global _KEY
    if _KEY is None:
        from cryptography.hazmat.primitives import serialization
        p = (os.environ.get("KALSHI_PRIVATE_KEY") or "").replace("\\n", "\n").strip()
        m = re.match(r"(-----BEGIN [A-Z ]+-----)(.*?)(-----END [A-Z ]+-----)", p, re.S)
        if not m:
            raise RuntimeError("private key missing or not PEM")
        body = re.sub(r"\s+", "", m.group(2))
        pem = m.group(1) + "\n" + "\n".join(body[i:i + 64] for i in range(0, len(body), 64)) + "\n" + m.group(3) + "\n"
        _KEY = serialization.load_pem_private_key(pem.encode(), password=None)
    return _KEY


def creds_ok():
    kid = (os.environ.get("KALSHI_API_KEY_ID") or "").strip()
    if not re.fullmatch(r"[0-9a-fA-F-]{20,64}", kid):
        return False, "KALSHI_API_KEY_ID is missing or is not a key id"
    try:
        _private_key()
    except Exception:
        return False, "KALSHI_PRIVATE_KEY is missing or unreadable"
    return True, ""


def _sign(method, path):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    ts = str(int(time.time() * 1000))
    sign_path = urllib.parse.urlparse(API + path).path
    msg = (ts + method + sign_path).encode()
    k = _private_key()
    if isinstance(k, Ed25519PrivateKey):
        sig = k.sign(msg)
    else:
        sig = k.sign(msg, padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH), hashes.SHA256())
    return {"KALSHI-ACCESS-KEY": (os.environ.get("KALSHI_API_KEY_ID") or "").strip(), "KALSHI-ACCESS-TIMESTAMP": ts,
            "KALSHI-ACCESS-SIGNATURE": base64.b64encode(sig).decode()}


def kreq(method, path, body=None, tries=4):
    """Signed request. Returns (status, json|None, error_code|None). Never raises; never logs headers."""
    for i in range(tries):
        h = {"Accept": "application/json", "User-Agent": UA, **_sign(method, path)}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        try:
            with urllib.request.urlopen(urllib.request.Request(API + path, data=data, headers=h, method=method), timeout=20) as r:
                return r.status, json.loads(r.read().decode() or "{}"), None
        except urllib.error.HTTPError as e:
            if e.code == 429 or e.code >= 500:
                time.sleep(0.5 * (2 ** i))
                continue
            try:
                err = json.loads(e.read().decode()).get("error") or {}
            except Exception:
                err = {}
            return e.code, None, (err.get("code") or str(e.code))
        except Exception as e:  # noqa: BLE001
            time.sleep(0.5 * (2 ** i))
            last = type(e).__name__
    return 0, None, "network"


def public_market(ticker):
    try:
        with urllib.request.urlopen(urllib.request.Request("%s/markets/%s" % (API, ticker), headers={"User-Agent": UA}), timeout=20) as r:
            return json.load(r).get("market") or {}
    except Exception:
        return {}


# ------------------------------------------------------------------ sizing + order
def taker_fee(n, p):
    return math.ceil(round(FEE_RATE * n * p * (1 - p) * 100, 6)) / 100.0


def size(price, target):
    """Whole contracts whose total (cost + taker fee) is in [STAKE_MIN, target<=STAKE_MAX]. None = skip."""
    target = min(max(target, STAKE_MIN), STAKE_MAX)
    best = None
    for n in range(1, 200):
        tot = round(n * price + taker_fee(n, price), 2)
        if tot <= target + 1e-9:
            best = (n, tot)
        else:
            break
    if not best:
        return None
    n, tot = best
    while tot < STAKE_MIN - 1e-9:
        n2 = n + 1
        t2 = round(n2 * price + taker_fee(n2, price), 2)
        if t2 > STAKE_MAX + 1e-9:
            return None
        n, tot = n2, t2
    return n, tot


def size_at_limit(limit_px, target):
    """Smallest whole-contract ticket whose WORST-case total (cost + taker fee, all filled at the limit) is at least the stake.

    Restores the old round-up: tickets cost at least the target stake at the limit (may run a few cents over
    because contracts are whole). None = skip if even 399 contracts cannot reach the stake.
    """
    target = min(max(target, STAKE_MIN), STAKE_MAX)
    for n in range(1, 400):
        tot = round(n * limit_px + taker_fee(n, limit_px), 2)
        if tot >= target - 1e-9:
            return n, tot
    return None


def limit_price(signal):
    """Fill tolerance: pay up to FILL_TOLERANCE above the signal price (cost side), never above MAX_LIMIT."""
    return round(min(MAX_LIMIT, signal + FILL_TOLERANCE), 4)


def build_order(ticker, side, price, contracts, tag):
    """V2 order shape: book side bid = long YES, ask = long NO; price is always the YES-leg price.
    Buying NO at q <=> ask (sell YES) at 1-q, so it can only fill at a NO cost of q or less."""
    yes_px = price if side == "yes" else round(1 - price, 4)
    return {"ticker": ticker, "client_order_id": tag, "side": "bid" if side == "yes" else "ask",
            "count": str(int(contracts)), "price": "%.4f" % yes_px, "time_in_force": "immediate_or_cancel",
            "self_trade_prevention_type": "taker_at_cross", "post_only": False, "reduce_only": False,
            "cancel_order_on_pause": True}


# ------------------------------------------------------------------ ledger maths
def pt_day(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(PT).strftime("%Y-%m-%d")


def totals(st, today):
    realized = sum(t.get("pnl") or 0 for t in st["trades"] if t.get("status") == "settled")
    realized_today = sum(t.get("pnl") or 0 for t in st["trades"] if t.get("status") == "settled" and t.get("pt_day") == today)
    open_risk = sum(t.get("total") or 0 for t in st["trades"] if t.get("status") in ("filled", "partial", "sent"))
    open_today = sum(t.get("total") or 0 for t in st["trades"] if t.get("status") in ("filled", "partial", "sent") and t.get("pt_day") == today)
    w = sum(1 for t in st["trades"] if t.get("status") == "settled" and (t.get("pnl") or 0) > 0)
    l = sum(1 for t in st["trades"] if t.get("status") == "settled" and (t.get("pnl") or 0) <= 0)
    return {"realized": round(realized, 2), "realized_today": round(realized_today, 2), "open_risk": round(open_risk, 2),
            "open_today": round(open_today, 2), "wins": w, "losses": l,
            "bankroll": round(BANKROLL_START + realized, 2), "available": round(BANKROLL_START + realized - open_risk, 2)}


def target_stake(tt=None, realized=0.0, open_risk=0.0):
    """10% of current bankroll, rounded to cents, floor $5, max $50, never above available.

    Returns None when available is under the $5 floor (caller should skip / treat as a bankroll cap).
    """
    if tt is not None:
        bankroll = float(tt["bankroll"])
        available = float(tt["available"])
    else:
        bankroll = round(BANKROLL_START + float(realized or 0), 2)
        available = round(bankroll - float(open_risk or 0), 2)
    stake = round(STAKE_PCT * bankroll, 2)
    stake = min(max(stake, STAKE_MIN), STAKE_MAX)
    stake = min(stake, round(available, 2))
    stake = round(stake, 2)
    if stake + 1e-9 < STAKE_MIN:
        return None
    return stake


def daily_stop_limit(tt=None, realized=0.0):
    """20% of current bankroll, rounded to cents, min $10, max $100. At $150 that is $30."""
    if tt is not None:
        bankroll = float(tt["bankroll"])
    else:
        bankroll = round(BANKROLL_START + float(realized or 0), 2)
    stop = round(STOP_PCT * bankroll, 2)
    return min(max(stop, STOP_MIN), STOP_MAX)


def daily_stopped(tt):
    return tt["realized_today"] <= -daily_stop_limit(tt) + 1e-9


def check(st, now, action, reason, extra=None):
    st["checks"].append({"at": _iso(now), "at_pt": _pt(now), "action": action, "reason": reason, **(extra or {})})
    st["checks"] = st["checks"][-60:]


# ------------------------------------------------------------------ reconcile with Kalshi
def _parse_fill(x, st=None):
    """Normalize one Kalshi fill the same way sync_account stores it."""
    tk = x.get("ticker") or x.get("market_ticker") or ""
    side = (x.get("outcome_side") or x.get("side") or "").lower()
    if side == "yes":
        px = _f(x.get("yes_price_dollars"))
        if px is None and x.get("yes_price") is not None:
            cents = _f(x.get("yes_price"), 0) or 0
            px = cents / 100.0 if cents > 1 else cents
    else:
        px = _f(x.get("no_price_dollars"))
        if px is None and x.get("no_price") is not None:
            cents = _f(x.get("no_price"), 0) or 0
            px = cents / 100.0 if cents > 1 else cents
    fid = x.get("fill_id") or x.get("trade_id")
    rec = {"ticker": tk, "side": side, "action": (x.get("action") or "").lower(),
           "count": _f(x.get("count_fp") if x.get("count_fp") is not None else x.get("count"), 0) or 0,
           "price": px, "fee": _f(x.get("fee_cost"), 0) or 0,
           "time": x.get("created_time") or x.get("time"), "order_id": x.get("order_id")}
    if st is not None:
        rec["bot"] = any(t.get("order_id") and t.get("order_id") == rec.get("order_id") for t in st.get("trades") or [])
    return fid, rec


def ticker_fills(st, ticker):
    """Fills for one ticker: cached account fills, plus a read-only GET when Kalshi answers."""
    out = {}
    for fid, f in ((st.get("account") or {}).get("fills") or {}).items():
        if (f.get("ticker") or "") == ticker:
            out[str(fid)] = dict(f)
    try:
        raw, ok = _pages("/portfolio/fills", "fills", {"limit": 200, "ticker": ticker}, 3)
        if ok:
            for x in raw:
                tk = x.get("ticker") or x.get("market_ticker") or ""
                if tk != ticker:
                    continue
                fid, rec = _parse_fill(x, st)
                if fid:
                    out[str(fid)] = rec
    except Exception:
        pass
    return list(out.values())


def opening_cost(t, fills):
    """Cost + fee of the bot's opening fills; falls back to the trade's recorded total."""
    oid = t.get("order_id")
    total = 0.0
    n = 0.0
    if oid:
        for f in fills:
            if f.get("order_id") == oid:
                c = f.get("count") or 0
                px = f.get("price")
                if px is None or c <= 0:
                    continue
                total += c * px + (f.get("fee") or 0)
                n += c
    if n > 0:
        return total
    if t.get("cost") is not None:
        return (t.get("cost") or 0) + (t.get("fee") or 0)
    return t.get("total") or 0


def early_sale(t, fills):
    """Detect contracts sold (or locked by trading the other side) after the bot's buy.

    Kalshi records a bot buy of NO as action=sell / side=no (an ask on the YES book),
    so the opening fill is excluded by order_id. A later fill on the opposite side
    (buy or sell) is treated as a close: selling NO at 99¢ is stored as a YES fill
    at 1¢, and the effective sale price of the held side is 1 − that price.
    Selling the held side on a later, different order is also a close.
    Returns None when the position was held to expiry.
    """
    bot_side = (t.get("side") or "").lower()
    if bot_side not in ("yes", "no"):
        return None
    opp = "no" if bot_side == "yes" else "yes"
    n_bot = t.get("fill_count") or 0
    if n_bot <= 0:
        return None
    oid = t.get("order_id")
    placed = t.get("placed_at") or ""
    sold = 0.0
    proceeds = 0.0
    sell_fees = 0.0
    sales = []
    for f in fills:
        if (f.get("ticker") or "") != t.get("ticker"):
            continue
        if oid and f.get("order_id") == oid:
            continue
        if (f.get("time") or "") < placed:
            continue
        n = f.get("count") or 0
        px = f.get("price")
        if n <= 0 or px is None:
            continue
        action = (f.get("action") or "").lower()
        fside = (f.get("side") or "").lower()
        is_sell_held = fside == bot_side and action == "sell"
        is_other_side = fside == opp
        if not (is_sell_held or is_other_side):
            continue
        take = min(n, n_bot - sold)
        if take <= 0:
            continue
        fee = (f.get("fee") or 0) * (take / n)
        if is_sell_held:
            sale_px = px
        else:
            sale_px = 1.0 - px
        proceeds += take * sale_px
        sell_fees += fee
        sold += take
        sales.append({"count": take, "price": sale_px, "fee": fee, "time": f.get("time"),
                      "order_id": f.get("order_id"), "fill_side": fside, "action": action})
    if sold <= 0:
        return None
    last_t = sales[-1].get("time")
    return {"sold": sold, "held": round(n_bot - sold, 8), "proceeds": proceeds, "sell_fees": sell_fees,
            "sold_price": proceeds / sold, "sold_at": last_t, "sales": sales}


def grade_trade(t, result, fills, now):
    """Settle a filled (or already-settled) trade, using early-sale P&L when contracts were sold."""
    sale = early_sale(t, fills)
    if sale:
        held_payout = sale["held"] * (1.0 if result == t.get("side") else 0.0)
        payout = sale["proceeds"] - sale["sell_fees"] + held_payout
        cost = opening_cost(t, fills)
        t["result"] = result
        t["payout"] = round(payout, 2)
        t["pnl"] = round(payout - cost, 2)
        t["status"] = "settled"
        t["settled_at"] = t.get("settled_at") or _iso(now)
        t["won"] = (t["pnl"] or 0) > 0
        t["closed_early"] = True
        t["sold_count"] = sale["sold"]
        t["sold_price"] = round(sale["sold_price"], 4)
        t["sold_proceeds"] = round(sale["proceeds"], 2)
        t["sold_fee"] = round(sale["sell_fees"], 4)
        t["sold_at"] = sale["sold_at"]
        if sale["sold_at"]:
            try:
                t["sold_at_pt"] = _pt(datetime.fromisoformat(str(sale["sold_at"]).replace("Z", "+00:00")))
            except Exception:
                pass
        t["held_count"] = sale["held"]
        return t
    payout = (t.get("fill_count") or 0) * (1.0 if result == t.get("side") else 0.0)
    t["result"], t["payout"] = result, round(payout, 2)
    t["pnl"] = round(payout - (t.get("total") or 0), 2)
    t["status"], t["settled_at"] = "settled", t.get("settled_at") or _iso(now)
    t["won"] = result == t.get("side")
    t.pop("closed_early", None)
    return t


def reconcile(st, now):
    for t in st["trades"]:
        if t.get("status") in ("sent", "partial") and t.get("order_id"):
            s, o, err = kreq("GET", "/portfolio/orders/%s" % t["order_id"])
            o = (o or {}).get("order") or {}
            if o:
                fc = _f(o.get("fill_count_fp"), 0) or 0
                cost = (_f(o.get("taker_fill_cost_dollars"), 0) or 0) + (_f(o.get("maker_fill_cost_dollars"), 0) or 0)
                fee = (_f(o.get("taker_fees_dollars"), 0) or 0) + (_f(o.get("maker_fees_dollars"), 0) or 0)
                if o.get("status") in ("canceled", "executed"):
                    t["fill_count"], t["cost"], t["fee"] = fc, round(cost, 2), round(fee, 2)
                    t["total"] = round(cost + fee, 2)
                    t["status"] = "filled" if fc > 0 else "unfilled"
        filled = t.get("status") == "filled"
        # Re-grade a settled trade that was booked as held-to-expiry if fills later show an early sale.
        repair = t.get("status") == "settled" and not t.get("closed_early")
        if not (filled or repair):
            continue
        fills = ticker_fills(st, t.get("ticker"))
        if filled:
            m = public_market(t["ticker"])
            res = (m.get("result") or "").lower()
            if not (m.get("status") in ("settled", "finalized", "determined") or res in ("yes", "no")):
                continue
            if res in ("yes", "no"):
                grade_trade(t, res, fills, now)
        elif early_sale(t, fills):
            res = (t.get("result") or "").lower()
            if res not in ("yes", "no"):
                m = public_market(t["ticker"])
                res = (m.get("result") or "").lower()
            if res in ("yes", "no"):
                # Keep the original settled_at; only the P&L / early-sale fields change.
                grade_trade(t, res, fills, now)


def _crypto_pot_from_balance(b):
    """Read-only: dollars in Kalshi exchange index 2 (Crypto & Commodities) from a GetBalance response.

    IndexedBalance.balance is a dollar string, unlike the top-level `balance` field (cents).
    Does not change how trading uses the all-index st["balance"].
    """
    for row in b.get("balance_breakdown") or []:
        try:
            idx = int(row.get("exchange_index"))
        except (TypeError, ValueError):
            continue
        if idx == CRYPTO_EXCHANGE_INDEX:
            pot = _f(row.get("balance"))
            return round(pot, 2) if pot is not None else None
    return None


def refresh_balance(st, now):
    s, b, err = kreq("GET", "/portfolio/balance")
    if s == 200 and b:
        cents = b.get("balance")
        dollars = _f(b.get("balance_dollars"))
        st["balance"] = round(dollars if dollars is not None else (cents or 0) / 100.0, 2)
        st["balance_at"] = _iso(now)
        st["crypto_pot"] = _crypto_pot_from_balance(b)
        st["crypto_pot_at"] = _iso(now)
        st["auth"] = {"ok": True, "at": _iso(now)}
        return st["balance"]
    st["auth"] = {"ok": False, "at": _iso(now), "error": err or str(s)}
    return None


# ------------------------------------------------------------------ account tracker (read-only)
BTC_PREFIX = "KXBTC"


def _ts(x):
    try:
        return datetime.fromisoformat(str(x).replace("Z", "+00:00")).timestamp()
    except Exception:
        return _f(x)


def _pages(path, key, params, max_pages):
    out, cur = [], None
    for _ in range(max_pages):
        q = dict(params, **({"cursor": cur} if cur else {}))
        s, d, err = kreq("GET", path + "?" + urllib.parse.urlencode(q))
        if s != 200 or not d:
            return out, False
        out += d.get(key) or []
        cur = d.get("cursor")
        if not cur:
            break
    return out, True


def settle_pnl(x):
    rev = _f(x.get("revenue_dollars"))
    if rev is None:
        rev = (_f(x.get("revenue"), 0) or 0) / 100.0
    cost = (_f(x.get("yes_total_cost_dollars"), 0) or 0) + (_f(x.get("no_total_cost_dollars"), 0) or 0)
    # A YES+NO pair always pays $1. Kalshi sometimes reports revenue 0 when a position
    # was closed early by buying the other side (or selling the held side), which would
    # otherwise book the full cost as a loss and tighten the $12 daily stop by mistake.
    yes_n = _f(x.get("yes_count_fp"), 0) or 0
    no_n = _f(x.get("no_count_fp"), 0) or 0
    result = (x.get("market_result") or x.get("result") or "").lower()
    matched = min(yes_n, no_n)
    unmatched_win = max(0.0, (yes_n if result == "yes" else no_n if result == "no" else 0.0) - matched)
    implied = matched + unmatched_win
    if implied > (rev or 0) + 1e-9:
        rev = implied
    return round(rev - cost - (_f(x.get("fee_cost"), 0) or 0), 2), round(rev, 2), round(cost, 2)


def sync_account(st, now):
    """Noel's Kalshi BTC account: open positions, settlements (P&L, record) and fills (trade log). BTC markets only."""
    acct = st.setdefault("account", {})
    acct.setdefault("settlements", {})   # stopgap: a stripped/older ledger may lack these keys
    acct.setdefault("fills", {})
    acct.setdefault("synced_ts", 0)
    since = max(0, int(acct.get("synced_ts") or 0) - 2 * 86400)
    p = {"limit": 1000}
    if since:
        p["min_ts"] = since
    sets, ok1 = _pages("/portfolio/settlements", "settlements", p, 1 if since else 25)
    for x in sets:
        if (x.get("ticker") or "").startswith(BTC_PREFIX):
            pnl, rev, cost = settle_pnl(x)
            k = "%s|%s" % (x.get("ticker"), x.get("settled_time"))
            acct["settlements"][k] = {"ticker": x.get("ticker"), "result": x.get("market_result"), "settled_time": x.get("settled_time"),
                                      "yes": _f(x.get("yes_count_fp"), 0), "no": _f(x.get("no_count_fp"), 0),
                                      "cost": cost, "revenue": rev, "fee": _f(x.get("fee_cost"), 0), "pnl": pnl}
    fills, ok2 = _pages("/portfolio/fills", "fills", p, 1 if since else 25)
    for x in fills:
        if (x.get("ticker") or x.get("market_ticker") or "").startswith(BTC_PREFIX):
            side = x.get("outcome_side") or x.get("side")
            px = _f(x.get("yes_price_dollars")) if side == "yes" else _f(x.get("no_price_dollars"))
            acct["fills"][x.get("fill_id") or x.get("trade_id")] = {
                "ticker": x.get("ticker") or x.get("market_ticker"), "side": side, "action": x.get("action"),
                "count": _f(x.get("count_fp"), 0), "price": px, "fee": _f(x.get("fee_cost"), 0), "time": x.get("created_time"),
                "order_id": x.get("order_id"), "bot": any(t.get("order_id") and t.get("order_id") == x.get("order_id") for t in st["trades"])}
    if len(acct["fills"]) > 3000:
        acct["fills"] = dict(sorted(acct["fills"].items(), key=lambda kv: kv[1].get("time") or "")[-3000:])
    pos, ok3 = _pages("/portfolio/positions", "market_positions", {"limit": 1000, "count_filter": "position"}, 3)
    openp = []
    for x in pos:
        tk = x.get("ticker") or ""
        n = _f(x.get("position_fp"), 0) or 0
        if not tk.startswith(BTC_PREFIX) or not n:
            continue
        side = "yes" if n > 0 else "no"
        m = public_market(tk) if len(openp) < 12 else {}
        bid = _f(m.get("yes_bid_dollars" if side == "yes" else "no_bid_dollars"))
        openp.append({"ticker": tk, "title": m.get("title"), "side": side, "contracts": abs(n),
                      "cost": _f(x.get("market_exposure_dollars"), 0), "fees": _f(x.get("fees_paid_dollars"), 0),
                      "bid": bid, "value": round(abs(n) * bid, 2) if bid is not None else None, "close_time": m.get("close_time"),
                      "bot": any(t.get("ticker") == tk and t.get("status") in ("filled", "sent", "partial") for t in st["trades"])})
    acct["open"] = openp
    if ok1 and ok2:
        acct["synced_ts"] = int(now.timestamp())
    acct["ok"] = ok1 and ok2 and ok3
    acct["at"] = _iso(now)
    today = now.astimezone(PT).strftime("%Y-%m-%d")
    S = list(acct["settlements"].values())
    tday = [x for x in S if x.get("settled_time") and datetime.fromtimestamp(_ts(x["settled_time"]), PT).strftime("%Y-%m-%d") == today]
    acct["summary"] = {"pnl_all": round(sum(x["pnl"] for x in S), 2), "pnl_today": round(sum(x["pnl"] for x in tday), 2),
                       "wins": sum(1 for x in S if x["pnl"] > 0), "losses": sum(1 for x in S if x["pnl"] <= 0),
                       "wins_today": sum(1 for x in tday if x["pnl"] > 0), "losses_today": sum(1 for x in tday if x["pnl"] <= 0),
                       "open_cost": round(sum(p["cost"] or 0 for p in openp), 2),
                       "open_value": round(sum(p["value"] or 0 for p in openp), 2), "settled_count": len(S), "fills_count": len(acct["fills"])}
    return acct


# ------------------------------------------------------------------ main hook
def step(v2_book, now=None):
    """Called once per bot tick after the paper race updates. Returns the public-safe summary for logging."""
    now = now or _now()
    st, ok = load_state()
    if not ok:
        print("  LIVE: ledger could not be decrypted (passcode missing/wrong) -> no live trading this tick", flush=True)
        return {"mode": mode(), "error": "ledger locked"}
    st["mode"] = mode()
    st["dry_run"] = dry_run()
    # Display baseline only (Since live start / shown bankroll). Trading caps stay in limits / BANKROLL_START.
    st["start_balance"] = DISPLAY_START_BALANCE
    st["start_at"] = DISPLAY_START_AT
    st["start_at_pt"] = DISPLAY_START_AT_PT
    cok, why = creds_ok()
    bal = None
    if cok:
        try:
            reconcile(st, now)
        except Exception as e:  # noqa: BLE001
            check(st, now, "ERROR", "reconcile failed (%s)" % type(e).__name__)
        bal = refresh_balance(st, now)
        if bal is not None:
            try:
                sync_account(st, now)
            except Exception as e:  # noqa: BLE001
                check(st, now, "ERROR", "account sync failed (%s)" % type(e).__name__)
    else:
        st["auth"] = {"ok": False, "at": _iso(now), "error": why}
    today = now.astimezone(PT).strftime("%Y-%m-%d")
    tt = totals(st, today)
    acct_today = ((st.get("account") or {}).get("summary") or {}).get("pnl_today")
    if acct_today is None:
        risk = st.get("risk") or {}
        if risk.get("day") == today:
            acct_today = risk.get("account_pnl_today")
    if acct_today is not None and acct_today < tt["realized_today"]:
        tt["realized_today"] = acct_today   # account-wide BTC P&L today counts toward the stop if it is worse
    st["totals"] = tt
    stop = daily_stop_limit(tt)
    stake_now = target_stake(tt)
    st["limits"] = {
        "bankroll_start": BANKROLL_START,
        "stake_pct": STAKE_PCT, "stake_min": STAKE_MIN, "stake_max": STAKE_MAX,
        "stake": stake_now, "stake_small": stake_now if stake_now is not None else STAKE_MIN,
        "stake_big": stake_now if stake_now is not None else STAKE_MIN,
        "stop_pct": STOP_PCT, "stop_min": STOP_MIN, "stop_max": STOP_MAX,
        "daily_loss_stop": stop, "one_per_window": True, "order_type": "limit IOC",
        "fill_tolerance": FILL_TOLERANCE,
    }
    st["daily_stop"] = {"day": today, "hit": daily_stopped(tt), "limit": stop, "realized_today": tt["realized_today"]}

    # --- did paper V2 open a ticket THIS tick? ---
    pos = (v2_book or {}).get("position") or None
    fresh = bool(pos and pos.get("entry_time") == _iso(now))
    if fresh:
        ticker, side, price = pos["ticker"], pos["side"], float(pos["entry_price"])
        stake = target_stake(tt)
        block = None
        limit_px = limit_price(price)
        sized = size_at_limit(limit_px, stake) if (stake is not None and MIN_PRICE <= price <= MAX_PRICE) else None
        if any(t.get("ticker") == ticker for t in st["trades"]):
            block = "already used this window's one entry"
        elif stake is None:
            block = "bankroll cap: available $%.2f < $%.2f floor" % (tt["available"], STAKE_MIN)
        elif not sized:
            block = "price %.2f can't make a $%.2f ticket" % (price, stake)
        elif daily_stopped(tt):
            block = "daily $%.0f loss stop hit for %s" % (stop, today)
        elif tt["realized_today"] - tt["open_today"] - sized[1] < -stop - 1e-9:
            block = "worst case would pass today's $%.0f loss stop" % stop
        elif tt["open_risk"] + sized[1] > tt["bankroll"] + 1e-9:
            block = "bankroll cap: open $%.2f + ticket $%.2f > $%.2f" % (tt["open_risk"], sized[1], tt["bankroll"])
        elif not cok:
            block = "Kalshi credentials not usable (%s)" % why
        elif bal is None:
            block = "could not read live Kalshi balance"
        elif bal + 1e-9 < sized[1]:
            block = "Kalshi balance $%.2f < ticket $%.2f" % (bal, sized[1])
        if block:
            check(st, now, "SKIP", block, {"ticker": ticker, "side": side, "price": price})
        else:
            n, tot = sized
            tag = "btcv2-%s-%d" % (ticker, int(now.timestamp()))
            body = build_order(ticker, side, limit_px, n, tag)
            if mode() != "on" or dry_run():
                check(st, now, "WOULD_BUY", "LIVE_TRADING is %s%s: order built and signed, not sent" % (mode(), " (dry run)" if dry_run() else ""),
                      {"ticker": ticker, "side": side, "price": price, "limit": limit_px, "contracts": n, "total": tot, "order": body})
            else:
                trade = {"ticker": ticker, "side": side, "signal_price": price, "limit_price": limit_px, "contracts": n, "planned_total": tot, "total": tot,
                         "client_order_id": tag, "placed_at": _iso(now), "placed_pt": _pt(now), "pt_day": today, "status": "sent",
                         "tier": stake, "close_time": pos.get("close_time"), "strike": pos.get("strike")}
                s, r, err = kreq("POST", "/portfolio/events/orders", body, tries=1)  # never auto-retry a write
                if s in (200, 201) and r:
                    trade["order_id"] = r.get("order_id")
                    fc = _f(r.get("fill_count"), 0) or 0
                    trade["fill_count"] = fc
                    trade["status"] = "sent" if fc > 0 else "unfilled"
                    if fc > 0:
                        avg = _f(r.get("average_fill_price"))
                        fee = (_f(r.get("average_fee_paid"), 0) or 0) * fc
                        if avg is not None:
                            px = avg if side == "yes" else round(1 - avg, 4)
                            trade["cost"], trade["fee"] = round(px * fc, 2), round(fee, 2)
                            trade["total"] = round(px * fc + fee, 2)
                    check(st, now, "BUY" if fc > 0 else "NO_FILL", "IOC limit %s %d @ %.0f¢ (signal %.0f¢): filled %g" % (side.upper(), n, limit_px * 100, price * 100, fc),
                          {"ticker": ticker})
                else:
                    trade["status"] = "rejected"
                    trade["error"] = err or str(s)
                    check(st, now, "ERROR", "order rejected (%s)" % (err or s), {"ticker": ticker})
                st["trades"].append(trade)
    else:
        check(st, now, "WAIT", "no new Version 2 entry this tick")
    t2 = totals(st, today)
    t2["realized_today"] = min(t2["realized_today"], tt["realized_today"])
    st["totals"] = t2
    st["risk"] = {"day": today, "account_pnl_today": acct_today}
    st["updated_at"], st["updated_at_pt"] = _iso(now), _pt(now)
    save_state(st)
    # Actions logs are public: print no balance, P&L or order details.
    print("  LIVE[%s%s]: auth %s | last check: %s" % (st["mode"], "/dry" if st["dry_run"] else "",
          "ok" if (st.get("auth") or {}).get("ok") else "FAIL", st["checks"][-1]["action"] if st["checks"] else "-"), flush=True)
    tt = st["totals"]
    return {"mode": st["mode"], "totals": tt}
