# Signal Desk

Type a company name, get **BUY / SELL / HOLD**, an entry zone, a stop-loss, targets and the
exact price triggers to act on, with every reason shown and the engine's real track record.
Then let it watch your stocks: scan lists, track your holdings, get an alert when a trigger fires,
and see how its past calls on *your* stocks turned out.

> Educational tool, not financial advice. The measured edge is modest (see *Accuracy*).

## What's in it

| Tab | What it does |
|---|---|
| **Analyze** | Verdict, score, confidence, reasons, long/short trade plan with tested exit rules, chart, every signal with its measured edge, the plan replayed on this stock, news and exchange filings. Shows the market regime, the next results date and NSE delivery %. ☆ adds the stock to your watchlist. |
| **Scanner** | Runs the full analysis on your watchlist, your holdings, or the Nifty 50 / 100 / 200 and ranks the verdicts with entry, stop, target and trigger levels. |
| **Portfolio** | Your Angel One demat holdings (read-only) plus positions you add by hand, with P&L, the current verdict, trailing stop and results date. |
| **Journal** | Every verdict you open or scan, scored once its horizon has passed: right direction or not, and the R the plan would have made. |
| **Alerts** | The daily job (scheduled task): what it found, a test-notification button, and whether the news score is actually predictive. |

## Run it

```powershell
.\run.ps1          # or double-click run.bat
```

Opens http://127.0.0.1:8000. First run creates `.venv` and installs `backend/requirements.txt`.

Command line, without the UI:

```powershell
cd backend
..\.venv\Scripts\python.exe -m app.cli "Reliance Industries" --horizon swing
```

Horizons: `short` (5 trading days), `swing` (10), `position` (30).

## Daily job, alerts and notifications

`python -m app.daily` (from `backend/`) does the end-of-day routine:

1. merges the latest NSE company announcements into a local archive,
2. downloads the day's NSE delivery file,
3. scans `DAILY_SCAN_LISTS` (default: watchlist, holdings, Nifty 50),
4. compares with the previous run and sends **one** summary: buy/sell trigger closes and verdict
   changes for stocks you hold or watch; trailing-stop breaks and results due within 3 trading days
   for holdings; new STRONG BUYs in the index lists,
5. scores journal entries whose horizon has passed and re-measures the news score.

Run it every weekday evening as a Windows scheduled task (19:00 by default, after NSE publishes the
delivery file; runs late if the PC was off):

```powershell
powershell -ExecutionPolicy Bypass -File schedule_daily.ps1             # install / update
powershell -ExecutionPolicy Bypass -File schedule_daily.ps1 -Time 18:30
powershell -ExecutionPolicy Bypass -File schedule_daily.ps1 -Remove     # uninstall
# or: Unregister-ScheduledTask -TaskName "SignalDesk Daily Scan"
```

Notifications: a Windows toast (turn off with `DESKTOP_NOTIFICATIONS=0`) and, optionally, Telegram:
create a bot with @BotFather, send it any message, read your chat id from
`https://api.telegram.org/bot<TOKEN>/getUpdates`, then set `TELEGRAM_BOT_TOKEN` and
`TELEGRAM_CHAT_ID` in `.env`. The Alerts tab has a *Test notification* button and a *Run now* button.
Progress is logged to `userdata/daily.log`.

## Your data

Everything you create stays in `userdata/` (git-ignored): `watchlist.json`, `holdings.json` (manual
positions), `journal.jsonl`, `alerts.jsonl`, `daily_state.json`, `scans/`, `nse_announcements.jsonl`
(rolling 60 days of exchange filings), `news_log.jsonl` / `news_stats.json`. Downloaded market data
caches (instrument list, NSE delivery files, results dates) live in `backend/.cache/`. Delete either
folder to start fresh.

## Price data: Angel One for Indian stocks

Without setup, all prices come from Yahoo Finance. With your Angel One account, NSE/BSE stocks and
Indian indices use official exchange candles from Angel One SmartAPI (free for account holders).

1. Log in at <https://smartapi.angelone.in> with your Angel One client ID, create an app and copy
   its **API key** (any redirect URL, e.g. `http://127.0.0.1`).
2. Enable TOTP at <https://smartapi.angelone.in/enable-totp> (client ID, MPIN, then the OTP). Copy
   the **text secret** shown under the QR code. You can still scan the QR into your authenticator app.
3. Copy `.env.example` to `.env` in the project folder and fill in `ANGEL_API_KEY`,
   `ANGEL_CLIENT_CODE`, `ANGEL_MPIN` and `ANGEL_TOTP_SECRET`.
4. Check it:

   ```powershell
   cd backend
   ..\.venv\Scripts\python.exe -m app.check_data RELIANCE.NS ^NSEI
   ```

What the app does with it:

- Logs in automatically (it generates the TOTP code from the secret) and logs in again when the
  session expires. After a failed login it uses Yahoo for 10 minutes instead of retrying, so a
  wrong MPIN can't lock your account.
- Angel's candles are raw exchange prices. Splits and bonus issues are back-adjusted by comparing
  them with Yahoo's adjusted series: the size of each adjustment comes from the prices, because
  Yahoo's split list can be wrong (Bajaj Finance's 2025 4:1 bonus + 1:2 split is listed as 2.0).
- Overnight gaps of 30% or more are flagged on the verdict card: neither source adjusts demergers
  (Tata Motors, Oct 2025).
- The last completed close is cross-checked against Yahoo; a difference above 1% is shown as a
  warning. The card's "Prices:" line names the source used.
- Any Angel problem (login, rate limit, unknown symbol) falls back to Yahoo, with a note on the card.
- The Portfolio tab reads your demat holdings (`getHolding`, read-only: the app never places orders).

Name search stays on Yahoo. If Yahoo search is down, a bare NSE symbol (e.g. `TMPV`) still works.
Your credentials stay in `.env` (ignored by git) and are sent only to Angel One.

## What it checks (40 signals)

| Category | Signals |
|---|---|
| Trend | price vs SMA200, EMA 20/50/200 stack, ADX/DI, Supertrend (+flip), Ichimoku cloud, swing structure (HH/HL), golden/death cross |
| Momentum | RSI exits from 30/70, RSI zone, MACD cross + histogram, stochastic cross, RSI divergence, relative strength vs index |
| Chart patterns | 55-day breakout, support bounce / resistance rejection, double top/bottom, head & shoulders (+inverse), ascending/descending/symmetrical triangles + breakouts, gaps |
| Candlesticks | hammer, hanging man, inverted hammer, shooting star, engulfing, piercing/dark cloud, morning/evening star, three soldiers/crows, harami, marubozu, dragonfly/gravestone doji (each only in the trend context it reverses) |
| Volume | OBV trend, volume surges, **NSE delivery % surge** (NSE stocks: a delivery % more than 1 SD above its 20-day mean on an up day reads as accumulation, on a down day as distribution) |
| Volatility | Bollinger re-entry, Bollinger squeeze breakout |
| Higher timeframe | weekly trend, index regime |

Besides the signals, every analysis checks the **next quarterly results date** (Yahoo calendar). If
results land inside the trade horizon, the card warns that results can gap past any stop and caps
confidence at Medium.

## How the verdict is made

1. **Each signal's edge is measured, not assumed.** `app/calibrate.py` replays every signal over
   250 stocks (the current Nifty 200 plus 50 US large caps, 2014 to 2024) and records how much more
   often than the base rate price moved the signal's way. Signals with a negative edge vote
   *against* their textbook direction and are labelled "contrarian".
2. **Market regime.** The same edges are also measured separately in bull, mixed and bear markets
   (from the index vs its 50/200-day averages). Per-regime edges are used only where, fitted on
   2014-2020, they ranked 2021-2024 outcomes better than the pooled edges: currently the 10- and
   30-day horizons. The verdict card shows today's regime.
3. **Score** = sum of (signal value x edge), mapped to -100..+100 with quantiles from the calibration
   period: +20 (BUY) is stronger than 70% of historical readings, +45 (STRONG BUY) stronger than 90%.
4. **Blend.** Technical score (weight 0.60), a per-stock gradient-boosted model (0.25 x its proven
   skill, usually 0) and news (0.15 x provider confidence x the measured news multiplier).
5. **Guards.** Warnings, and confidence capped at Medium, when quarterly results fall inside the
   horizon or the stock is in a deep downtrend.
6. **Trade plan.** Entry zone near the current price or a pullback level, stop just beyond the
   nearest real support/resistance (or the ATR stop), targets pulled in front of resistance, a
   chandelier trailing stop, buy/sell triggers and position sizing. The stop width and profit
   target are *tested*: `analysis/plan_sim.py` replays them on every BUY reading in the basket
   (entry next open, stop checked before target, gaps through the stop exit at the open, time exit,
   costs) and the plan card shows that record. The Analyze tab also replays the plan on the stock
   itself.

Signals at bar *t* use only bars <= *t*; `tests/test_engine.py` and `tests/test_features.py` check this.

## Accuracy (out of sample: Jan 2025 to Dec 2026, 250 stocks)

Weights, regimes, score scale and exit rules were all fixed with data up to 2024.

| Horizon | AUC | STRONG BUY -> price higher | BUY -> higher | Base rate |
|---|---|---|---|---|
| 5 days | 0.508 | 52.4% | 49.5% | 50.3% |
| 10 days | 0.516 | 53.8% | 50.8% | 51.0% |
| 30 days | 0.530 | 59.9% | 52.4% | 53.1% |

At 30 days STRONG BUY works in both markets: 59.1% vs 52.8% on the 200 NSE stocks, 68.8% vs 54.2%
on the 50 US stocks. **SELL readings did not predict declines** (STRONG SELL only slightly at 30
days); treat SELL as "avoid / protect profits", not as a short signal. Following the verdicts cut
average drawdown (-25% vs -33%) but returned less than buy & hold (+13.4% vs +19.6%).

**Exit rules**, tested on every BUY reading in 2025-26 (entry next open, 0.1% cost a side):

| Horizon | Rules | R per trade | Win rate | Trades |
|---|---|---|---|---|
| 5 days | 1.5x ATR stop, 2.5R target, 3-ATR trail, 10-day exit | -0.015 | 41% | 8,994 |
| 10 days | 2x ATR stop, 2.5R target, 3-ATR trail, 20-day exit | +0.016 | 39% | 5,525 |
| 30 days | 3x ATR stop, 2.5R target, 3-ATR trail, 60-day exit | +0.035 | 37% | 3,856 |

These are the defaults: none of the 20 stop/target pairs tried beat them on held-out 2021-2024 data
(at 10 and 30 days none even made money on 2014-2020). Tight 1-ATR stops lost in every period. The
plan's job is to cap losses, not to add edge; the 5-day plan is slightly negative after costs.

The delivery-surge signal has a small positive edge on its bullish side (+0.4 to +0.8 pp).
The textbook way of combining these signals, which this project started with, was *worse than
random* (AUC 0.45 at 30 days on the original 40-stock basket); measuring each signal fixed that.

Known biases: the basket is today's index members (survivorship bias favours dip-buying); results
may not transfer to small caps or companies in structural decline.

Refresh the calibration every few months: `cd backend; ..\.venv\Scripts\python.exe -m app.calibrate`
(about 25 minutes the first time, which also downloads NSE delivery files back to 2013).

## News: exchange filings, headlines, and your LLM

The default provider (`NEWS_PROVIDER=official`) combines:

- **NSE company announcements** (Indian stocks), from NSE's public RSS feed. The feed covers only
  the last ~13 hours, so the server (every 30 minutes) and the daily job merge it into a local
  archive that builds up over time. Routine compliance filings are dropped; the rest are scored by
  category (order wins, buybacks and bonuses positive; insolvency, defaults, auditor resignations
  and regulator observations negative) and count 1.5x a headline.
- **Yahoo Finance headlines**, scored with a keyword list.

Every news score is logged, and the daily job checks it against the price 10 trading days later.
Once 100 non-neutral scores have been checked, the news weight is multiplied by
`clip(edge / 5 pp, 0, 2)`: news that proves useless fades out, news that proves useful can count
double. The Alerts tab shows the running numbers.

**Plugging in your LLM:** implement `score_with_llm` in
[backend/app/news/llm_provider.py](backend/app/news/llm_provider.py) (it receives the filings and
headlines and returns `{"sentiment": -1..1, "reason": str}` per item), then start with
`NEWS_PROVIDER=llm`. The score is blended into the verdict with weight `NEWS_WEIGHT x confidence x`
the measured multiplier, and your model's reasons appear in the News panel.

## Configuration (environment variables or `.env`)

| Variable | Default | Meaning |
|---|---|---|
| `ANGEL_API_KEY` / `ANGEL_CLIENT_CODE` / `ANGEL_MPIN` / `ANGEL_TOTP_SECRET` | empty | Angel One SmartAPI login; all four turn it on |
| `MARKET_DATA_PROVIDER` | `auto` | `auto` (Angel One for NSE/BSE when configured) or `yahoo` |
| `CROSS_CHECK_TOLERANCE` | 0.01 | warn when the last close differs from Yahoo's by more than this |
| `NEWS_PROVIDER` | `official` | `official` (NSE filings + headlines), `headlines`, `llm` or `none` |
| `DAILY_SCAN_LISTS` | `watchlist,holdings,nifty50` | lists the daily job scans (`nifty100`, `nifty200` also work) |
| `DAILY_HORIZON` | `swing` | horizon for the daily scan and alerts |
| `SCAN_WORKERS` | 3 | parallel analyses during a scan |
| `DESKTOP_NOTIFICATIONS` | 1 | Windows toast after the daily job |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | empty | optional Telegram alert summary |
| `DELIVERY_SIGNAL` | 1 | NSE delivery % signal for NSE stocks |
| `USERDATA_DIR` | `<project>/userdata` | where your watchlist, holdings, journal and alerts are stored |
| `NEWS_WEIGHT` / `ML_WEIGHT` / `TECH_WEIGHT` | 0.15 / 0.25 / 0.60 | blend weights |
| `BUY_THRESHOLD` / `STRONG_THRESHOLD` | 20 / 45 | verdict cut-offs on the score |
| `HISTORY_PERIOD` | `5y` | daily history downloaded per analysis |
| `CACHE_TTL_SECONDS` | 900 | price-data cache |
| `COST_PER_SIDE` | 0.001 | trading cost in backtests |

## API

| Endpoint | Purpose |
|---|---|
| `GET /api/analyze?q=<name or ticker>&horizon=swing` | full analysis (also recorded in the journal) |
| `GET /api/search?q=` · `GET /api/news?symbol=&name=` · `GET /api/health` · `GET /api/config` | autocomplete, news only, status |
| `GET /api/lists` | scan lists with counts |
| `GET/POST /api/watchlist`, `DELETE /api/watchlist/{symbol}` | watchlist |
| `POST /api/scan` `{list, horizon, news}` → `{job}`; `GET /api/scan/{job}`; `GET /api/scan/latest?list=&horizon=` | scanner |
| `GET /api/portfolio[?refresh=true]`, `POST /api/portfolio` `{symbol, qty, avg_price}`, `DELETE /api/portfolio/{symbol}` | holdings |
| `GET /api/journal`, `POST /api/journal/score` | prediction journal |
| `GET /api/alerts`, `POST /api/alerts/run`, `GET /api/alerts/status`, `POST /api/alerts/test` | alerts and the daily job |

## Layout

```
backend/app/
  main.py              FastAPI + serves frontend/
  engine.py            orchestrates one analysis
  calibrate.py         builds analysis/priors.json (edges, regime edges, score scale,
                       plan rules, track record)
  cli.py               command-line verdict
  check_data.py        shows which price source is used and whether Angel One login works
  scanner.py           list scans (background jobs, saved results)
  journal.py           prediction journal and its scoring
  portfolio.py         Angel One holdings + manual positions
  alerts.py            alert rules, Windows toast, Telegram
  daily.py             the end-of-day job
  watchlist.py, universe.py, userdata.py   lists (watchlist, holdings, Nifty 50/100/200) and storage
  data/market_data.py  source selection, split/bonus adjustment, gap flags, cross-check, cache
  data/angel_one.py    Angel One SmartAPI client (TOTP login, instruments, candles, holdings)
  data/nse_delivery.py NSE delivery % files (cache + panel)
  data/events.py       next results date (Yahoo calendar)
  data/index_snapshot.json  bundled Nifty 50/100/200 members (refreshed weekly from NSE)
  analysis/            indicators, candlesticks, chart_patterns, signals, scoring, regime,
                       backtest, plan_sim, priors, ml_model, trade_plan
  news/                provider interface, NSE filings, official (filings + headlines),
                       keyword baseline, LLM plug-in, news-score log
schedule_daily.ps1     installs the weekday scheduled task
frontend/              index.html, css/, js/ (vanilla JS + TradingView Lightweight Charts)
backend/tests/         offline tests (no network)
```

Market data from Angel One SmartAPI (NSE/BSE, when configured) and Yahoo Finance via `yfinance`
(unofficial, may be delayed or change without notice). The calibration in `analysis/priors.json`
was built from Yahoo prices; rerun `app.calibrate` after setting up Angel One to rebuild the NSE
part from exchange data.
