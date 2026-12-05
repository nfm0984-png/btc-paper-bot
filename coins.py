#!/usr/bin/env python3
"""Paper-only Version 2 bots for Kalshi's other 15-minute crypto markets, plus 2-leg Combos.

PAPER ONLY. This module never places orders, never reads KALSHI_* secrets, and never touches
live_trader.py, the V1 live mirror, the Long-shot test, or the BTC ledgers. Every coin bot trades the
REAL Kalshi 15-minute market for its coin: the actual open contract (ticker + window), the real Kalshi
ask at decision time (re-quoted at fill; fills only within +3¢ of the signal ask, capped at 99¢, else
logged as no-fill), Kalshi's taker fee, and Kalshi's official settlement result.

Strategy = the same Version 2 rules the BTC bot uses (data/strategy_config.json, read-only here).
BTC-dollar thresholds (strike gap, flat-EMA band, volatility floor) are converted to the same
percentage of price, so e.g. a $30 gap at BTC $43,700 becomes ~0.069% of the coin's price.

State: data/coins/<COIN>.json, data/combos.json. Dashboard: docs/coins.json.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from itertools import combinations
from pathlib import Path
from typing import Any, Optional

import bot

ROOT = Path(__file__).resolve().parent
COIN_DIR = ROOT / "data" / "coins"
COMBOS_PATH = ROOT / "data" / "combos.json"
DASH_PATH = ROOT / "docs" / "coins.json"

COIN_START = 50.00
COMBO_START = 50.00
COMBO_STAKE = 5.00
MAX_COMBOS_PER_WINDOW = 2
FILL_TOLERANCE = 0.03
FILL_CAP = 0.99
THIN_AVG_VOLUME = 5000.0   # contracts per settled window; below this the coin is flagged thin and skipped
THIN_SPREAD = 0.05         # live Yes spread wider than 5¢ blocks new entries

# Active Kalshi 15-minute crypto series (checked Dec 5, 2026). ADA, BCH and TON series exist but
# had no open or recent markets, so they are left out until Kalshi lists them again.
COINS: dict[str, dict] = {
    "ETH": {"name": "Ethereum", "series": "KXETH15M", "cb": "ETH-USD", "kr": "ETHUSD"},
    "SOL": {"name": "Solana", "series": "KXSOL15M", "cb": "SOL-USD", "kr": "SOLUSD"},
    "XRP": {"name": "XRP", "series": "KXXRP15M", "cb": "XRP-USD", "kr": "XRPUSD"},
    "DOGE": {"name": "Dogecoin", "series": "KXDOGE15M", "cb": "DOGE-USD", "kr": "DOGEUSD"},
    "BNB": {"name": "BNB", "series": "KXBNB15M", "cb": "BNB-USD", "kr": "BNBUSD"},
    "HYPE": {"name": "Hyperliquid", "series": "KXHYPE15M", "cb": "HYPE-USD", "kr": "HYPEUSD"},
    "NEAR": {"name": "NEAR", "series": "KXNEAR15M", "cb": "NEAR-USD", "kr": "NEARUSD"},
    "ZEC": {"name": "Zcash", "series": "KXZEC15M", "cb": "ZEC-USD", "kr": "ZECUSD"},
}
SKIPPED = {
    "ADA": "Kalshi KXADA15M has no open or recent markets",
    "BCH": "Kalshi KXBCH15M has no open or recent markets",
    "TON": "Kalshi KXTON15M has no open or recent markets",
}


def kalshi_markets(series: str, status: str, limit: int) -> list[dict]:
    q = urllib.parse.urlencode({"series_ticker": series, "status": status, "limit": str(limit)})
    return (bot.http_get_json(f"{bot.KALSHI_API}/markets?{q}") or {}).get("markets") or []


def kalshi_market(ticker: str) -> Optional[dict]:
    data = bot.http_get_json(f"{bot.KALSHI_API}/markets/{urllib.parse.quote(ticker)}")
    return (data or {}).get("market") or None


def cb_candles(product: str, gran: int, end_ts: int) -> list[dict]:
    start_ts = end_ts - gran * 299
    s = datetime.fromtimestamp(start_ts, tz=bot.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    e = datetime.fromtimestamp(end_ts, tz=bot.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    raw = bot.http_get_json(f"https://api.exchange.coinbase.com/products/{product}/candles?granularity={gran}&start={s}&end={e}")
    if not isinstance(raw, list):
        raise RuntimeError("bad coinbase payload")
    rows = {int(r[0]): bot._norm_cb(r) for r in raw}
    return [rows[k] for k in sorted(rows)]


def kr_candles(pair: str, gran: int, end_ts: int) -> list[dict]:
    start = end_ts - gran * 299
    data = bot.http_get_json(f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval={gran // 60}&since={start}")
    if data.get("error"):
        raise RuntimeError(str(data["error"]))
    key = next(k for k in data["result"] if k != "last")
    return [
        {"time": int(r[0]), "open": float(r[1]), "high": float(r[2]), "low": float(r[3]), "close": float(r[4]), "volume": float(r[6])}
        for r in data["result"][key] if int(r[0]) <= end_ts
    ]


def candles(cfg: dict, gran: int, end_ts: int) -> tuple[list[dict], str]:
    need = bot.min_candles_for(gran)
    try:
        c = cb_candles(cfg["cb"], gran, end_ts)
        if len(c) >= need:
            return c, "coinbase"
    except Exception:
        pass
    c = kr_candles(cfg["kr"], gran, end_ts)
    if len(c) < need:
        raise RuntimeError(f"only {len(c)} {gran}s candles")
    return c, "kraken"


def spot_price(cfg: dict) -> tuple[float, str]:
    try:
        return float(bot.http_get_json(f"https://api.exchange.coinbase.com/products/{cfg['cb']}/ticker")["price"]), "coinbase"
    except Exception:
        d = bot.http_get_json(f"https://api.kraken.com/0/public/Ticker?pair={cfg['kr']}")
        return float(next(iter(d["result"].values()))["c"][0]), "kraken"


def fetch_coin(sym: str, now_ts: int) -> dict:
    cfg = COINS[sym]
    out: dict[str, Any] = {"sym": sym}
    try:
        out["open"] = kalshi_markets(cfg["series"], "open", 5)
        out["settled"] = kalshi_markets(cfg["series"], "settled", 20)
        for gran, key in ((60, "c1"), (300, "c5"), (900, "c15"), (3600, "c1h")):
            out[key], out["src"] = candles(cfg, gran, now_ts + 60)
        out["price"], out["price_src"] = spot_price(cfg)
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"[:200]
    return out


def load(path: Path, default: dict) -> dict:
    try:
        return json.loads(path.read_text())
    except Exception:
        return default


def new_book(sym: str, now: datetime) -> dict:
    return {
        "coin": sym, "name": COINS[sym]["name"], "series": COINS[sym]["series"], "paper_only": True,
        "starting_balance": COIN_START, "cash": COIN_START, "position": None, "trades": [],
        "checks": [], "windows": {}, "no_fills": [], "created_at": bot.iso_utc(now), "created_at_pt": bot.fmt_pt(now),
    }


def scaled_params(p: "bot.StrategyParams", scale: float) -> "bot.StrategyParams":
    d = p.as_dict()
    for k in ("min_strike_gap_usd", "ema_flat_dollars", "min_volatility_usd"):
        d[k] = float(d[k]) * scale
    return bot.params_from_dict(d)


def window_info(m: dict) -> dict:
    close = m.get("close_time")
    return {
        "window": bot.contract_window_label(close) if close else None,
        "open_time_pt": bot.fmt_pt(m["open_time"]) if m.get("open_time") else None,
        "close_time": close,
        "close_time_pt": bot.fmt_pt(close) if close else None,
    }


def activity(data: dict, mp: Optional[dict]) -> dict:
    vols = [bot.dollars(m.get("volume_fp")) or 0.0 for m in (data.get("settled") or [])[:8]]
    avg = round(sum(vols) / len(vols), 0) if vols else None
    spread = None
    if mp and mp.get("yes_ask") is not None and mp.get("yes_bid") is not None:
        spread = round(float(mp["yes_ask"]) - float(mp["yes_bid"]), 2)
    oi = None
    for m in data.get("open") or []:
        if mp and m.get("ticker") == mp.get("ticker"):
            oi = bot.dollars(m.get("open_interest_fp"))
    thin_reasons = []
    if avg is None or avg < THIN_AVG_VOLUME:
        thin_reasons.append(f"avg settled-window volume {avg or 0:,.0f} < {THIN_AVG_VOLUME:,.0f} contracts")
    if spread is not None and spread > THIN_SPREAD + 1e-9:
        thin_reasons.append(f"live spread {spread * 100:.0f}¢ > {THIN_SPREAD * 100:.0f}¢")
    return {
        "avg_settled_volume": avg, "live_volume": (mp or {}).get("volume"), "open_interest": oi,
        "spread": spread, "thin": bool(thin_reasons), "thin_reasons": thin_reasons,
    }


def relabel(text: Optional[str], sym: str) -> Optional[str]:
    return text.replace("BTC", sym) if isinstance(text, str) else text


def step_coin(sym: str, data: dict, params: "bot.StrategyParams", btc_ref: Optional[float], now: datetime) -> tuple[dict, list[dict]]:
    path = COIN_DIR / f"{sym}.json"
    book = load(path, new_book(sym, now))
    cfg = COINS[sym]
    new_entries: list[dict] = []
    book["error"] = data.get("error")
    if data.get("error"):
        book["updated_at"], book["updated_at_pt"] = bot.iso_utc(now), bot.fmt_pt(now)
        bot.save_json(path, book)
        return book, new_entries
    bot.KALSHI_MARKET_URL = "https://kalshi.com/markets/" + cfg["series"].lower() + "/{ticker}"
    now_ts = int(now.timestamp())
    price = float(data["price"])
    scale = (price / btc_ref) if btc_ref else None
    p = scaled_params(params, scale) if scale else params
    c1, c5, c15, c1h = data["c1"], data["c5"], data["c15"], data["c1h"]
    s1, s5 = bot.compute_indicators(c1, 30), bot.compute_indicators(c5, 24)
    s15, s1h = bot.compute_indicators(c15, 20), bot.compute_indicators(c1h, 24)
    pick = lambda c, s, ago: (bot.indicators_at(c, s, now_ts - ago) or (None, None))[1]  # noqa: E731
    i1, i5, i15, i1h = pick(c1, s1, 60), pick(c5, s5, 300), pick(c15, s15, 900), pick(c1h, s1h, 3600)
    market = bot.pick_live_market(data["open"], data["settled"], now)
    mp = bot.market_payload(market, now) if market else None
    act = activity(data, mp)
    feats = bot.build_live_features(
        candles_1m=c1, series_1m=s1, ind_1m=i1, ind_5m=i5, ind_15m=i15, ind_1h=i1h, btc_price=price,
        strike=(mp or {}).get("strike"), remaining_sec=(mp or {}).get("remaining_sec"),
        yes_ask=(mp or {}).get("yes_ask"), yes_bid=(mp or {}).get("yes_bid"),
        no_ask=(mp or {}).get("no_ask"), no_bid=(mp or {}).get("no_bid"), ticker=(mp or {}).get("ticker"),
        ts=now_ts - 60, include_live_books=False, params=p,
    )
    events: list[str] = []
    cash, position, trades, events, sig, yes_bid, no_bid, _pn, _lw = bot.step_paper_book(
        float(book.get("cash") or COIN_START), book.get("position"), list(book.get("trades") or []), events,
        market, data["settled"], i1, i5, price, now, allow_new_entries=False,
        stake=bot.STAKE_NORMAL, params=p, features=feats, max_trades_per_window=1,
    )
    windows = dict(book.get("windows") or {})
    fill_note = None
    if position is None and market and sig.action in ("BUY_YES", "BUY_NO") and sig.ask is not None:
        if act["thin"]:
            fill_note = "Skipped: market too thin (" + "; ".join(act["thin_reasons"]) + ")"
        else:
            # Re-quote the real Kalshi contract at fill time; fill only within +3¢ of the signal ask.
            fresh = None
            try:
                fresh = kalshi_market(market["ticker"])
            except Exception:
                fresh = None
            fmp = bot.market_payload(fresh, now) if fresh else mp
            side = sig.side or "yes"
            fill_ask = (fmp or {}).get("yes_ask" if side == "yes" else "no_ask")
            limit = min(FILL_CAP, round(float(sig.ask) + FILL_TOLERANCE, 2))
            if fill_ask is None or float(fill_ask) > limit + 1e-9:
                fill_note = f"No fill: Kalshi {side.upper()} ask {bot.cents_label(fill_ask)} above the {bot.cents_label(limit)} limit (signal {bot.cents_label(sig.ask)} +3¢)"
            else:
                opened = bot.open_trade(cash, fresh or market, side, float(fill_ask), relabel(sig.reason, sym), now,
                                        stake=float(sig.base_stake or bot.STAKE_NORMAL), strength=sig.strength)
                if opened:
                    cash, position, log = opened
                    wi = window_info(fresh or market)
                    extra = {"coin": sym, "signal_ask": sig.ask, "kalshi_url": position["kalshi_url"], **wi}
                    position.update(extra)
                    log.update(extra)
                    trades.append(log)
                    windows[position["ticker"]] = wi
                    new_entries.append({"coin": sym, **position})
                    fill_note = f"Filled {side.upper()} {position['contracts']}x @ {bot.cents_label(fill_ask)} (signal {bot.cents_label(sig.ask)})"
                else:
                    fill_note = "Signal fired but not enough paper cash for a ticket after fees"
        if fill_note and not fill_note.startswith("Filled"):
            nf = list(book.get("no_fills") or [])
            nf.append({"t_pt": bot.fmt_pt(now), "ticker": market["ticker"], "note": fill_note})
            book["no_fills"] = nf[-30:]
    # Make sure every trade row carries its Kalshi window + entry time.
    out_trades = []
    for t in trades:
        t = dict(t)
        w = windows.get(t.get("ticker")) or {}
        for k, v in w.items():
            t.setdefault(k, v)
        t.setdefault("coin", sym)
        t["reason_exit"] = relabel(t.get("reason_exit"), sym)
        out_trades.append(t)
    trades = out_trades[-300:]
    equity = bot.mark_equity(cash, position, yes_bid, no_bid)
    stats = bot.trade_stats(trades)
    check = {
        "t": bot.iso_utc(now), "t_pt": bot.fmt_pt(now), "action": sig.action, "label": sig.label,
        "reason": relabel(sig.reason, sym), "ticker": (mp or {}).get("ticker"), "price": price,
        "strike": (mp or {}).get("strike"), "yes_ask": (mp or {}).get("yes_ask"), "no_ask": (mp or {}).get("no_ask"),
        "fill": fill_note,
    }
    checks = (list(book.get("checks") or []) + [check])[-40:]
    book.update({
        "cash": bot.round_money(cash), "position": bot.decorate_position(position, yes_bid, no_bid), "trades": trades,
        "checks": checks, "windows": dict(list(windows.items())[-60:]), "equity": equity,
        "pnl": bot.round_money(equity - float(book.get("starting_balance") or COIN_START)), "stats": stats,
        "market": ({**mp, **window_info(market)} if mp else None), "activity": act, "price": price,
        "price_src": data.get("price_src"), "candle_src": data.get("src"),
        "scale_vs_btc": scale, "gates_scaled": {
            "min_strike_gap": p.min_strike_gap_usd, "ema_flat": p.ema_flat_dollars,
            "min_strike_gap_pct": (p.min_strike_gap_usd / price * 100) if price else None,
        },
        "events": [relabel(e, sym) for e in events][-10:],
        "updated_at": bot.iso_utc(now), "updated_at_pt": bot.fmt_pt(now),
    })
    bot.save_json(path, book)
    return book, new_entries


def market_result(ticker: str, cache: dict) -> Optional[str]:
    if ticker in cache:
        return cache[ticker]
    try:
        m = kalshi_market(ticker) or {}
        r = m.get("result") if m.get("result") in ("yes", "no") else None
    except Exception:
        r = None
    cache[ticker] = r
    return r


def step_combos(books: dict[str, dict], new_entries: list[dict], settled_by_coin: dict, now: datetime) -> dict:
    st = load(COMBOS_PATH, {
        "paper_only": True, "starting_balance": COMBO_START, "cash": COMBO_START, "stake": COMBO_STAKE,
        "open": [], "closed": [], "created_at_pt": bot.fmt_pt(now),
    })
    cash = float(st.get("cash") or COMBO_START)
    results: dict[str, Optional[str]] = {}
    for mlist in settled_by_coin.values():
        for m in mlist:
            if m.get("result") in ("yes", "no"):
                results[m["ticker"]] = m["result"]
    still_open, closed = [], list(st.get("closed") or [])
    for c in st.get("open") or []:
        res = [market_result(l["ticker"], results) for l in c["legs"]]
        if any(r is None for r in res):
            still_open.append(c)
            continue
        hits = [l["side"] == r for l, r in zip(c["legs"], res)]
        for l, r, h in zip(c["legs"], res, hits):
            l["result"], l["hit"] = r, h
        won = all(hits)
        payout = round(c["contracts"] * 1.0, 2) if won else 0.0
        cash = bot.round_money(cash + payout)
        c.update({"status": "won" if won else "lost", "payout": payout,
                  "pnl": bot.round_money(payout - c["total_in"]), "settled_pt": bot.fmt_pt(now)})
        closed.append(c)
    # Pair this window's fresh coin entries into 2-leg combos (each coin used once per window).
    by_window: dict[str, list[dict]] = {}
    for e in new_entries:
        by_window.setdefault(e.get("close_time") or "", []).append(e)
    used = {(c["close_time"], l["coin"]) for c in still_open for l in c["legs"]}
    per_window = {}
    for c in still_open:
        per_window[c["close_time"]] = per_window.get(c["close_time"], 0) + 1
    # Also allow pairing a fresh entry with an earlier open coin position in the same window.
    for sym, b in books.items():
        pos = b.get("position")
        if pos and pos.get("close_time") and not any(e["coin"] == sym for e in by_window.get(pos["close_time"], [])):
            if pos["close_time"] in by_window:
                by_window[pos["close_time"]].append({"coin": sym, **pos})
    for close_time, legs in by_window.items():
        fresh = {e["coin"] for e in new_entries if (e.get("close_time") or "") == close_time}
        legs = [l for l in legs if (close_time, l["coin"]) not in used]
        legs.sort(key=lambda l: float(l.get("entry_price") or 1))
        for a, b in combinations(legs, 2):
            if per_window.get(close_time, 0) >= MAX_COMBOS_PER_WINDOW:
                break
            if a["coin"] == b["coin"] or (close_time, a["coin"]) in used or (close_time, b["coin"]) in used:
                continue
            if a["coin"] not in fresh and b["coin"] not in fresh:
                continue
            price = round(float(a["entry_price"]) * float(b["entry_price"]), 4)
            if price <= 0 or price >= 1:
                continue
            n = int(COMBO_STAKE // price)
            while n > 0 and n * price + bot.kalshi_taker_fee(n, price) > COMBO_STAKE + 1e-9:
                n -= 1
            if n < 1:
                continue
            fee = bot.kalshi_taker_fee(n, price)
            total = bot.round_money(n * price + fee)
            if total > cash + 1e-9:
                continue
            cash = bot.round_money(cash - total)
            legs_out = [{
                "coin": l["coin"], "ticker": l["ticker"], "side": l["side"], "entry_price": l["entry_price"],
                "entry_time_pt": l.get("entry_time_pt"), "window": l.get("window"), "kalshi_url": l.get("kalshi_url"),
                "strike": l.get("strike"),
            } for l in (a, b)]
            still_open.append({
                "id": f"{close_time}-{a['coin']}-{b['coin']}", "status": "open", "close_time": close_time,
                "window": a.get("window"), "legs": legs_out, "price": price, "contracts": n, "fee": fee,
                "total_in": total, "potential_payout": float(n), "opened_pt": bot.fmt_pt(now),
            })
            used |= {(close_time, a["coin"]), (close_time, b["coin"])}
            per_window[close_time] = per_window.get(close_time, 0) + 1
    open_cost = sum(float(c["total_in"]) for c in still_open)
    wins = sum(1 for c in closed if c.get("status") == "won")
    st.update({
        "cash": bot.round_money(cash), "open": still_open, "closed": closed[-300:],
        "wins": wins, "losses": len(closed) - wins,
        "pnl": bot.round_money(sum(float(c.get("pnl") or 0) for c in closed)),
        "equity": bot.round_money(cash + open_cost),
        "updated_at_pt": bot.fmt_pt(now),
        "note": ("Combos pair two coin bots' real Kalshi entries from the same 15-minute window. Price = the two legs' "
                 "Kalshi entry prices multiplied; it pays $1 per contract only if both legs settle in our favor. "
                 "These coins usually move together with Bitcoin, so the legs are correlated: a combo is closer to "
                 "one bet made twice than two independent bets."),
    })
    bot.save_json(COMBOS_PATH, st)
    return st


def coin_card(b: dict) -> dict:
    keep = ("coin", "name", "series", "starting_balance", "cash", "equity", "pnl", "stats", "position", "market",
            "activity", "price", "price_src", "gates_scaled", "error", "updated_at_pt", "created_at_pt", "no_fills")
    card = {k: b.get(k) for k in keep}
    card["trades"] = list(reversed(b.get("trades") or []))[:25]
    card["checks"] = list(reversed(b.get("checks") or []))[:6]
    return card


def run() -> int:
    now = bot.utc_now()
    COIN_DIR.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    cfg = bot.load_strategy_config()
    params = bot.params_from_dict(cfg.get("params"))
    now_ts = int(now.timestamp())
    with ThreadPoolExecutor(max_workers=4) as ex:
        btc_fut = ex.submit(bot.fetch_live_price)
        datas = dict(zip(COINS, ex.map(lambda s: fetch_coin(s, now_ts), COINS)))
        try:
            btc_ref = float(btc_fut.result()[0])
        except Exception:
            btc_ref = None
    books, entries = {}, []
    for sym in COINS:
        try:
            books[sym], ne = step_coin(sym, datas[sym], params, btc_ref, now)
            entries += ne
        except Exception as exc:  # noqa: BLE001
            print(f"  COINS {sym}: skipped ({type(exc).__name__}: {exc})", flush=True)
            books[sym] = load(COIN_DIR / f"{sym}.json", new_book(sym, now))
            books[sym]["error"] = f"{type(exc).__name__}"
    combos = step_combos(books, entries, {s: d.get("settled") or [] for s, d in datas.items()}, now)
    dash = {
        "generated_at": bot.iso_utc(now), "generated_at_pt": bot.fmt_pt(now), "paper_only": True,
        "strategy_version": cfg.get("version"), "btc_ref_price": btc_ref,
        "rules": ("Same Version 2 rules as the BTC bot (read from its strategy config each tick). Dollar gates are "
                  "converted to the same % of price. Real Kalshi 15-minute contracts only: entry at the live Kalshi ask "
                  "(fills within +3¢ of the signal ask, else no-fill), Kalshi taker fee, settled by Kalshi's official result. "
                  "$4/$8 tickets like V2 paper, max one trade per window, $50 paper book per coin."),
        "coins": [coin_card(books[s]) for s in COINS],
        "skipped": [{"coin": k, "reason": v} for k, v in SKIPPED.items()],
        "combos": {**{k: v for k, v in combos.items() if k not in ("closed",)},
                   "closed": list(reversed(combos.get("closed") or []))[:40]},
    }
    bot.save_json(DASH_PATH, dash)
    for s in COINS:
        b = books[s]
        st = b.get("stats") or {}
        print(f"  COINS {s}: {b.get('error') or (b.get('checks') or [{}])[-1].get('label')} | equity ${float(b.get('equity') or b.get('cash') or 0):.2f} "
              f"| {st.get('wins', 0)}W-{st.get('losses', 0)}L", flush=True)
    print(f"  COMBOS: {len(combos['open'])} open, {combos['wins']}W-{combos['losses']}L, cash ${combos['cash']:.2f} | coins tick {time.time() - t0:.1f}s", flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(run())
    except Exception as exc:  # noqa: BLE001
        print(f"COINS: tick failed ({type(exc).__name__}: {exc})", file=sys.stderr)
        raise SystemExit(0)
