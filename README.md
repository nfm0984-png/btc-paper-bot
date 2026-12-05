# Kalshi 15-Minute BTC Bot (Version 2 real money + account tracker)

**Dec 5, 2026:** Version 1 paper trading is a **live-bot mirror** (paper only — it never sends a Kalshi order)
so it can be compared with Version 2. It takes the same entries the live bot would (Version 2 signals), at 10%
of bankroll per bet ($5 floor, $50 max), fills only if the actual ask is within the signal + 3¢ (capped at 99¢),
and uses the same $150 cap and 20% daily stop ($10–$100; $30 at the $150 start) as `live_trader.py`. The old
Version 1.2 chart book is archived on the Trades tab, not deleted.
A paper-only **Long-shot $5 test** sits next to the Version 1 live mirror: same fills, but bets under 40¢
(or the learned cutoff) use a flat $5 (or the learned stake), and everything else stays at 10% of bankroll.
Its own hourly learner may retune those paper-only settings; it never changes live orders or the live bot.
Version 2 is still the real-money trader (`live_trader.py`) on Noel's Kalshi account, and the dashboard's first tab
is a read-only tracker for the Kalshi Bitcoin account (balance, open BTC positions, today/all-time P&L, record,
full fill log, daily stop).

Real-money rules (hard-coded in `live_trader.py`; the hourly learner never changes them): $150 bankroll
(open risk + new ticket never exceeds $150 + realized P&L, and the live Kalshi balance is checked before each order),
stake is 10% of current bankroll rounded to cents (floor $5, hard max $50, never above available), one entry per 15-minute window,
limit immediate-or-cancel orders at most 3¢ above the Version 2 signal price (capped at 99¢), daily loss stop is 20% of current bankroll
(min $10, max $100; $30 at the $150 start) per PT day (worst case incl. open tickets). Orders are sent only when the repo variable `LIVE_TRADING` is `on`
(`LIVE_DRY_RUN=1` builds and signs but never sends). Secrets: `KALSHI_API_KEY_ID`, `KALSHI_PRIVATE_KEY`,
`KALSHI_SCANNER_PASSCODE` (Actions secrets only). The live ledger `docs/live.json` is AES-GCM encrypted with the same
passcode gate as the other dashboards.

---

Original paper-bot notes:

A live **Buy Yes / Buy No / Wait** signal bot for Kalshi’s 15-minute Bitcoin contract (`KXBTC15M` — “BTC price up in the next 15 mins?”). It runs on GitHub Actions (an hourly job loops `bot.py` every 5 minutes for ~50 minutes), learns from settled windows every hour, and publishes a dashboard on GitHub Pages.

**Live dashboard:** https://nfm0984-png.github.io/btc-paper-bot/

This bot uses only public market data and simulated money. There are no API keys, no secrets, and no real Kalshi orders.

## What it does

- Reads the live `KXBTC15M` contract (ticker, strike, time left, Yes/No bid and ask) from Kalshi’s public API.
- Pairs it with Coinbase 1-minute, 5-minute, 15-minute, and 1-hour BTC/USD candles (Kraken fallback) for EMA, RSI, MACD, VWAP, ATR, and momentum, plus a live market reader (Coinbase/Kraken order-book and taker flow, Kalshi KXBTC15M book, and a spot-fair probability from realized volatility).
- Makes a plain-English call: **BUY YES**, **BUY NO**, **HOLD**, **SELL / TAKE PROFIT**, **CUT LOSS**, or **WAIT**. Early exits only fire if a walk-forward-validated rule is turned on.
- Papers a **$100** Version 2 book inside a flat **$4–$8** band (**no 2× press**). Version 2.2 sizes **$4** when fair-value edge is under 8¢ and **$8** when it is 8¢ or more. **Version 1** is now a paper live-bot mirror: **$150** start, **10% of bankroll** per bet (**$5–$50**), fill only if the ask is within the Version 2 signal + 3¢, and a **20%** daily stop (**$10–$100**). Every Version 2 ticket’s total cost, including Kalshi’s real quadratic taker fee, stays between **$4 and $8**.
- Grades each ticket against Kalshi’s official Yes/No settlement.
- Can run a separate **1-hour $40 paper session** (the completed run is archived on the Trades tab) alongside the ongoing $100 book, with a live countdown and a check log of every 5-minute scan.
- Runs a live **Head-to-Head race** on the dashboard: **Version 1 (Live mirror, paper)** vs **Version 2 · Strict Rules** (the learned `strategy_config.json`, at most one trade per window, only when every filter passes). Version 2 keeps its $100 bankroll and $4 / $8 edge-weighted tickets. Version 1 starts at $150 and copies the live bot’s entries at 10% of bankroll ($5–$50), with a +3¢ fill rule and the 20% daily stop ($10–$100). The old Version 1.2 chart book (and earlier races) stay on the Trades tab. The live bot still follows Version 2 only.
- Backtests the same rules on recent settled windows using **real 1-minute Kalshi quotes** plus official settlements — no made-up fills.
- **Learns every hour** (`learn.py`, `.github/workflows/learn.yml`) on GitHub Actions ($0 Grok Bot usage). It keeps a rolling 7–14 day history of settled windows, walk-forward tests new parameter sets (train on the older ~70%, validate on the newest ~30%), and only promotes a new `data/strategy_config.json` version when unseen validation dollar P&L is strictly higher than the live config by at least $1.50, overall P&L is positive, drawdown is acceptable, and a 3-hour promotion cooldown has passed — never just because profit factor rose.
- The dashboard polls Coinbase every 20 seconds for a live BTC price and 1-minute indicators. Kalshi’s API blocks browser CORS, so contract quotes and paper-trade grading refresh with each Actions run.

## Strategy (plain English)

Starting rules (**v1**): **Buy Yes** when all of these are true: 1-minute EMA 9 > 21, close above EMA 50, MACD histogram positive, RSI 52–75, the 5-minute trend agrees, BTC is at least $20 above the strike, Yes is 35¢–72¢, and at least 2 minutes remain. **Buy No** is the bearish mirror. The live bot reads the current band and filters from `data/strategy_config.json`, so the hourly learner can tighten or loosen those numbers when unseen results actually improve.

**Wait** if the tape is choppy, the quotes are too expensive, or the window is almost over. The bot will not buy a very expensive Yes just to be “right.”

**Hold to official settlement** by default. A walk-forward test on 15-minute Kalshi bid paths found that the old 80¢ / +15¢ take-profit and −12¢ stop-loss rules lost money on unseen windows versus holding to expiry. The hourly learner still scores those exit rules (and 1m/5m/15m/1h chart modes plus fair-value edge gates) and will only turn an early-exit or extra chart/market-reader filter on if it improves unseen dollar P&L and drawdown.

## How it runs

```text
python3 bot.py
```

No third-party Python packages are required (Python 3.11+). The paper-trade loop (`python3 bot.py` every 5 minutes inside the hourly Actions job) writes `data/state.json`, `data/backtest.json`, and `docs/data.json`. The hourly learner (`python3 learn.py`) writes `data/strategy_config.json`, `data/history_windows.json`, `data/learning_log.json`, and merges a `learning` payload into the dashboard — it never resets the paper books. `.github/workflows/trade.yml` and `learn.yml` use separate concurrency groups and rebase-retry on push so they don’t clobber each other. GitHub Pages serves `docs/` from `main`.

## Important

Paper trading only. Not financial advice. Kalshi settles these contracts on CF Benchmarks’ BRTI, which can differ slightly from Coinbase’s last price. A backtest is not a promise of future results.
