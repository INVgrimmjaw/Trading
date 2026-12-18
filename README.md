# Signal Desk

Type a company name, get **BUY / SELL / HOLD**, an entry zone, a stop-loss, targets and the
exact price triggers to act on, with every reason shown and the engine's real track record.
Then let it watch your stocks: scan lists, track your holdings, get an alert when a trigger fires,
and see how its past calls on *your* stocks turned out.

> Educational tool, not financial advice. The measured edge is modest (see *Accuracy*).

## What's in it

| Tab | What it does |
|---|---|
| **Analyze** | Verdict, score, confidence, reasons, long/short trade plan with tested exit rules, chart, every signal with its measured edge, the plan replayed on this stock, news and exchange filings (read by an LLM on Groq once you add a key). Shows the market regime, the next results date, NSE delivery %, a fundamentals check and insider (promoter/director) trades. ☆ adds the stock to your watchlist. |
| **Scanner** | Runs the full analysis on your watchlist, your holdings, or the Nifty 50 / 100 / 200 and ranks the verdicts with entry, stop, target and trigger levels, flagging weak fundamentals and insider buying or selling. |
| **Rank** | Momentum ranking of the Nifty 200 (top 20 to hold, re-ranked monthly), with an honest backtest of the rule, including the period where it lagged. |
| **Paper** | Two pretend accounts that follow the app's advice exactly (STRONG BUY signals, and the momentum top 20) so you can see what it would have done with money. |
| **Portfolio** | Your Angel One demat holdings plus positions you add by hand, with P&L, the current verdict, trailing stop and results date. Optional: set a stop-loss (GTT) on Angel One after a preview and a confirmation. |
| **Journal** | Every verdict you open or scan, scored once its horizon has passed: right direction or not, the R the plan would have made, and whether the fundamentals and insider checks helped. |
| **Alerts** | The daily job (scheduled task): what it found, a test-notification button, Telegram command and news-reader status, and whether the news score is actually predictive. |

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

Horizons: `short` (5 trading days), `swing` (10), `position` (30). The default is `position`, the
only horizon where the verdicts have shown a clear out-of-sample edge (see *Accuracy*).

## Daily job, alerts and notifications

`python -m app.daily` (from `backend/`) does the end-of-day routine:

1. merges the latest NSE company announcements and insider-trade filings into local archives,
2. downloads the day's NSE delivery file,
3. scans `DAILY_SCAN_LISTS` (default: watchlist, holdings, Nifty 50) on `DAILY_HORIZON` (default 30 days),
4. compares with the previous run and sends **one** summary: buy/sell trigger closes and verdict
   changes for stocks you hold or watch; trailing-stop breaks and results due within 3 trading days
   for holdings; new STRONG BUYs in the index lists,
5. re-ranks momentum (`RANK_LIST`) and updates the two paper accounts,
6. scores journal entries whose horizon has passed and re-measures the news score.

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

### Telegram commands

With the bot set up, the running server also answers messages (turn off with `TELEGRAM_COMMANDS=0`).
It only replies to `TELEGRAM_CHAT_ID`; messages from anyone else are ignored.

| Message | Reply |
|---|---|
| `TCS` or `/a TCS 10d` | verdict, plan, triggers, fundamentals and insider notes (`5d`, `10d`, `30d`; default 30d) |
| `/watch Infosys`, `/unwatch INFY`, `/watchlist` | manage the watchlist; the list shows the latest daily-scan verdicts |
| `/rank 10` | today's momentum top 10 |
| `/paper` | paper-account equity and returns vs the Nifty 50 |
| `/alerts` | the latest alerts |

`python -m app.telegram_bot --whoami` (from `backend/`) checks the token. Only one copy of the
server can poll a bot token at a time.

## Your data

Everything you create stays in `userdata/` (git-ignored): `watchlist.json`, `holdings.json` (manual
positions), `journal.jsonl`, `alerts.jsonl`, `daily_state.json`, `scans/`, `nse_announcements.jsonl`
(rolling 60 days of exchange filings), `nse_insider.jsonl` / `nse_insider_seen.json` (180 days of
insider trades), `news_log.jsonl` / `news_stats.json`, `ranking_<list>.json`, `paper.json`,
`telegram_offset.json` and `orders.jsonl` (every stop-loss preview, order and cancellation, without
credentials). Downloaded caches (instrument list, NSE delivery files, results dates, fundamentals,
the LLM's headline scores) live in `backend/.cache/`. Delete either folder to start fresh.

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
- The Portfolio tab reads your demat holdings (`getHolding`). The app places no orders unless you
  switch on stop-loss orders (`ANGEL_ORDERS=1`, see below).

Name search stays on Yahoo. If Yahoo search is down, a bare NSE symbol (e.g. `TMPV`) still works.
Your credentials stay in `.env` (ignored by git) and are sent only to Angel One.

### Stop-loss orders on Angel One (optional, off by default)

With `ANGEL_ORDERS=1`, Angel One holdings get a **Set stop…** button (Portfolio tab, and *If you already
hold it* on the Analyze tab). It creates a GTT rule: a SELL limit order that Angel One sends to the
exchange only if the price falls to the trigger (valid for a year unless cancelled).

- The trigger is pre-filled with the plan's trailing stop or stop-loss; the limit defaults to 1% below
  the trigger, so a fast fall can skip past it and leave the order unfilled.
- **Preview first.** The server checks that you hold the shares, that the quantity is at most your
  holding and that the trigger is below the last price, then shows the exact order. Nothing is sent.
- **Then confirm.** A second click and a browser confirmation send it. A preview works once and expires
  after 5 minutes; your holding is checked again before sending.
- The app only ever sends SELL rules for shares you hold: it never buys and never shorts.
- A network error is never retried automatically (the order may or may not have reached Angel One):
  check the Angel One app before trying again.
- Open rules are listed on the Portfolio tab with a Cancel button. Every step is logged to
  `userdata/orders.jsonl`.

The GTT endpoints follow Angel One's published SmartAPI SDK; they have not been exercised against a
live account by this project, so place your first one with a small quantity and check it in the
Angel One app.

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
   horizon or the stock is in a deep downtrend. A BUY on a company with a red fundamentals flag
   (losses, profit down 25%+, or debt over 2x equity outside banks and finance) gets a warning and
   confidence capped at 64. This check is *not* backtested; the Journal measures it as you go.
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

## Momentum ranking (Rank tab)

A separate, simpler strategy: rank the Nifty 200 by past return, hold the top 20 in equal weights,
re-rank at every month end. Four measures were tested (12-month and 6-month return skipping the
latest month, 3-month return, and 12-month return per unit of volatility), each with and without a
filter that keeps only stocks above their 200-day average. The rule was fixed in advance: take the
best measure on 2014-2020, keep it only if it also beat the list on 2021-2024, then leave it alone.

That picked **6-month return, skipping the last month, no trend filter**. Results for the top 20
vs. buying all 200 stocks equally (0.1% cost a side, monthly turnover about 38%):

| Period | Return a year | All 200, equal weight | Difference | Worst drawdown |
|---|---|---|---|---|
| 2014-2020 (fit) | 36.1% | 22.6% | +13.5% | -33% |
| 2021-2024 (validation) | 62.7% | 39.7% | +22.9% | -15% |
| Jan 2025 - Dec 2026 (out of sample, 23 months) | 3.3% | 11.1% | **-7.8%** | -19% |

The rule has **lagged since it was chosen**, and it beat the list in only 39% of those months. The
Nifty 50 gained 8.4% in total over the same 23 months. Two other measures did better out of sample
(12-month return, +8.8% a year over the list, for one), but switching now would be choosing with
hindsight, so the tested rule stays. All periods use today's index members, which flatters every
number above (most of all the early years). Momentum also tends to fall hardest in sharp reversals.

Rerun the backtest with `..\.venv\Scripts\python.exe -m app.ranking --backtest` (from `backend/`,
about a minute with cached prices); it rewrites `backend/app/analysis/ranking.json`.

## Paper trading (Paper tab)

Two accounts of `PAPER_CAPITAL` (default 10 lakh) follow the app's advice so its calls are judged on
money, not on hit rates. Nothing is sent to a broker. The daily job updates them every evening.

- **Signals:** every STRONG BUY in the daily 30-day scan of `PAPER_SIGNAL_LIST` (Nifty 50) is bought
  at the next day's open, sized so the distance to the stop-loss risks `PAPER_RISK_PCT` (1%) of the
  account, with at most `PAPER_MAX_POSITIONS` (10) open. It exits with the same rules the backtest
  uses: stop-loss, trailing stop, 2.5R target or the 60-day time limit. Signals older than 5 days are
  ignored, so a missed evening never trades on stale verdicts.
- **Momentum:** holds the Rank tab's top 20 in equal weights and swaps at the first open after each
  month's new ranking.

Both pay 0.1% a side and are compared with the Nifty 50 from the day they start. Reset either one
from the Paper tab.

## Fundamentals and insider trades (context, not backtested)

- **Fundamentals** (Yahoo Finance, cached for a day): red flags for losses over the last four quarters,
  quarterly profit down 25% or more on a year ago, or debt above 2x equity (not applied to banks and
  finance companies); amber flags for smaller drops, debt above 1x equity or a P/E above 80; a green
  flag for ROE of 15%+ with growing sales and profit. A red flag caps a BUY's confidence (see
  *Guards*). The Scanner has a "Buy, fundamentals not weak" filter.
- **Insider trades** (NSE filings, last 90 days): the value promoters, directors and key managers
  bought and sold on the open market, plus pledges. Shown on the Analyze tab and in scans, and fed
  into the news score.

Neither has been backtested here: Yahoo has no point-in-time history of fundamentals, and NSE's
insider data is only collected from today. The Journal splits scored BUY verdicts by both, so you
can see whether they help on your own record.

## News: exchange filings, insider trades, headlines, and an LLM

The news items come from three sources:

- **NSE company announcements** (Indian stocks), from NSE's public RSS feed. The feed covers only
  the last ~13 hours, so the server (every 30 minutes) and the daily job merge it into a local
  archive that builds up over time. Routine compliance filings are dropped; the rest are scored by
  category (order wins, buybacks and bonuses positive; insolvency, defaults, auditor resignations
  and regulator observations negative) and count 1.5x a headline.
- **NSE insider-trade disclosures** (SEBI PIT Regulation 7), from NSE's public insider RSS feed and
  the XBRL file behind each filing. Open-market buying by promoters, directors and key managers
  scores positive, selling negative (half as strongly: insiders sell for many reasons), pledges and
  pledge invocations negative; gifts, ESOPs and other off-market transfers are shown but not scored.
  These items count 1.5x a headline. The feed carries only the latest ~50 filings, so this history
  also starts on the day you first run the app and builds up.
- **Yahoo Finance headlines**, scored with a keyword list.

With `NEWS_PROVIDER=official` the rules above score them; with `llm` (the default) an LLM reads them
(below), and the rules remain the fallback.

Every news score is logged, and the daily job checks it against the price 10 trading days later.
Once 100 non-neutral scores have been checked, the news weight is multiplied by
`clip(edge / 5 pp, 0, 2)`: news that proves useless fades out, news that proves useful can count
double. The Alerts tab shows the running numbers.

### LLM news reader (default: Groq)

Instead of a keyword list, an LLM reads the newest `LLM_MAX_ITEMS` filings, insider trades and
headlines for the stock and rates each one's likely effect on the share price (-1 to +1) with a
one-line reason, shown in the News panel. It is the default (`NEWS_PROVIDER=llm`) and uses
**Groq** (`LLM_PROVIDER=groq`) with OpenAI's open-weight `openai/gpt-oss-120b`. Set it up:

1. Create a free API key at <https://console.groq.com/keys>.
2. Copy `.env.example` to `.env` (if you haven't) and set `GROQ_API_KEY`. Restart the app.
3. Check one stock: `..\.venv\Scripts\python.exe -m app.news.llm_provider TCS.NS` (from `backend/`).
   The Alerts tab shows the reader's status.

Until the key is set, news is scored with the keyword rules and the News panel says so.

Details:

- Answers are forced into a fixed JSON shape (strict structured outputs), reasoning effort `low`.
  Change the model with `LLM_MODEL` (for example `openai/gpt-oss-20b`, faster and cheaper).
- Each item is scored once and cached for 45 days (`backend/.cache/llm_news_scores.json`), so a stock
  needs a request only when it has news the reader hasn't seen. A daily scan of about 60 stocks
  makes up to one request per stock.
- **Groq's free plan has low limits** (requests and tokens per minute and per day; your exact limits
  are on the Groq console). Short waits are retried; when a longer wait or the daily cap is hit, the
  app stops calling Groq until the limit resets and uses keyword scoring meanwhile. Scores already
  cached keep working. The Alerts tab shows when this is happening.
- Only the company name, ticker and the public news items are sent to Groq. Headlines are treated as
  untrusted data: the prompt tells the model to ignore any instructions in them.
- To use Claude instead: `LLM_PROVIDER=claude` plus `ANTHROPIC_API_KEY` (or `ant auth login`);
  default model `claude-opus-5-5`, a few US cents per stock the first time.
- Both are called over HTTPS with `requests` (no SDK). Each key goes only to its own provider.

The LLM score goes through the same log and multiplier as any news score: it earns weight in the
verdict only if it proves predictive.

## Configuration (environment variables or `.env`)

| Variable | Default | Meaning |
|---|---|---|
| `ANGEL_API_KEY` / `ANGEL_CLIENT_CODE` / `ANGEL_MPIN` / `ANGEL_TOTP_SECRET` | empty | Angel One SmartAPI login; all four turn it on |
| `MARKET_DATA_PROVIDER` | `auto` | `auto` (Angel One for NSE/BSE when configured) or `yahoo` |
| `CROSS_CHECK_TOLERANCE` | 0.01 | warn when the last close differs from Yahoo's by more than this |
| `NEWS_PROVIDER` | `llm` | `llm` (filings, insider trades + headlines read by an LLM), `official` (same items, keyword rules), `headlines` or `none` |
| `LLM_PROVIDER` | `groq` | `groq` or `claude` |
| `GROQ_API_KEY` / `ANTHROPIC_API_KEY` | empty | key for the chosen LLM (Claude also accepts `ant auth login`) |
| `LLM_MODEL` / `LLM_EFFORT` / `LLM_MAX_ITEMS` | provider default / `low` / 25 | `openai/gpt-oss-120b` on Groq, `claude-opus-5-5` on Claude |
| `FUNDAMENTALS` | 1 | fundamentals check (Yahoo Finance) and its BUY confidence cap |
| `DEFAULT_HORIZON` | `position` | horizon the app opens with |
| `DAILY_SCAN_LISTS` | `watchlist,holdings,nifty50` | lists the daily job scans (`nifty100`, `nifty200` also work) |
| `DAILY_HORIZON` | `position` | horizon for the daily scan and alerts |
| `RANK_LIST` / `RANK_TOP_N` | `nifty200` / 20 | momentum ranking list and how many to hold |
| `PAPER_CAPITAL` / `PAPER_RISK_PCT` / `PAPER_MAX_POSITIONS` | 1000000 / 1.0 / 10 | paper accounts: capital, % of equity risked per signal trade, open positions |
| `PAPER_SIGNAL_LIST` / `PAPER_MIN_ACTION` | `nifty50` / `STRONG BUY` | which scan feeds the signals account, and the weakest verdict it buys |
| `TELEGRAM_COMMANDS` | 1 | let the Telegram bot answer commands |
| `ANGEL_ORDERS` | 0 | allow stop-loss (GTT) orders on Angel One, always previewed and confirmed |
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
| `GET /api/rank/latest?list=`, `POST /api/rank?list=` → `{job}`, `GET /api/rank/{job}` | momentum ranking and its backtest record |
| `GET /api/paper`, `POST /api/paper/update`, `GET /api/paper/status`, `POST /api/paper/reset?account=` | paper accounts |
| `GET /api/orders`, `POST /api/orders/stoploss/preview` `{symbol, trigger, limit?, qty?}`, `POST /api/orders/stoploss` `{preview_id, confirm}`, `DELETE /api/orders/{rule_id}?symbol=` | Angel One stop-loss GTT rules (only with `ANGEL_ORDERS=1`) |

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
  ranking.py           momentum ranking + its backtest (analysis/ranking.json)
  paper.py             the two paper-trading accounts
  telegram_bot.py      Telegram commands (long polling)
  watchlist.py, universe.py, userdata.py   lists (watchlist, holdings, Nifty 50/100/200) and storage
  data/market_data.py  source selection, split/bonus adjustment, gap flags, cross-check, cache
  data/angel_one.py    Angel One SmartAPI client (TOTP login, instruments, candles, holdings)
  data/nse_delivery.py NSE delivery % files (cache + panel)
  data/events.py       next results date (Yahoo calendar)
  data/fundamentals.py profit, debt, ROE, P/E flags (Yahoo Finance)
  data/angel_orders.py stop-loss GTT rules: preview, confirm, place, list, cancel
  data/index_snapshot.json  bundled Nifty 50/100/200 members (refreshed weekly from NSE)
  analysis/            indicators, candlesticks, chart_patterns, signals, scoring, regime,
                       backtest, plan_sim, priors, ml_model, trade_plan
  news/                provider interface, NSE filings, NSE insider trades, official
                       (filings + insider + headlines), keyword baseline, LLM news reader with
                       Groq and Claude clients, news-score log
schedule_daily.ps1     installs the weekday scheduled task
frontend/              index.html, css/, js/ (vanilla JS + TradingView Lightweight Charts)
backend/tests/         offline tests (no network)
```

Market data from Angel One SmartAPI (NSE/BSE, when configured) and Yahoo Finance via `yfinance`
(unofficial, may be delayed or change without notice). The calibration in `analysis/priors.json`
was built from Yahoo prices; rerun `app.calibrate` after setting up Angel One to rebuild the NSE
part from exchange data.
