"""HTTP API + static frontend.

Run from the project root:
    .venv\\Scripts\\python.exe -m uvicorn app.main:app --app-dir backend --port 8000
then open http://127.0.0.1:8000
"""
import os
import threading
import time
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import (alerts, config, daily, engine, journal, paper, portfolio, ranking, scanner, telegram_bot, universe,
               watchlist)
from .analysis import priors, signals
from .data import angel_one, angel_orders, market_data
from .news import filings, get_provider, insider
from .news import llm_provider
from .news import log as news_log

ANNOUNCEMENT_REFRESH = 30 * 60


def _announcement_loop() -> None:
    """Keep the local NSE announcement and insider-trade archives growing while the server runs."""
    while True:
        for fn in (filings.refresh, insider.refresh):
            try:
                fn()
            except Exception:
                pass
        time.sleep(ANNOUNCEMENT_REFRESH)

FRONTEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "frontend"))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Fetch Angel One's instrument list and log in while the browser opens,
    # so the first analysis doesn't wait for it.
    if angel_one.available():
        threading.Thread(target=angel_one.warm, daemon=True).start()
    if config.NEWS_PROVIDER.lower() in ("official", "llm"):
        threading.Thread(target=_announcement_loop, daemon=True).start()
    telegram_bot.start_background()
    yield


app = FastAPI(title="Stock Signal Engine", version="1.0.0", lifespan=lifespan)


@app.get("/api/health")
def health():
    return {"status": "ok", "news_provider": get_provider().name, "priors": priors.meta(),
            "market_data": market_data.provider_status()}


@app.get("/api/config")
def get_config():
    return {
        "horizons": [{"key": k, **v} for k, v in config.HORIZONS.items()],
        "default_horizon": config.DEFAULT_HORIZON,
        "thresholds": {"buy": config.BUY_THRESHOLD, "strong": config.STRONG_THRESHOLD},
        "news_provider": get_provider().name,
        "market_data": market_data.provider_status(),
        "signals": len(signals.META),
        "orders": angel_orders.status(),
        "llm": llm_provider.status(),
        "telegram_commands": telegram_bot.enabled(),
    }


@app.get("/api/search")
def search(q: str = Query(..., min_length=1, max_length=80)):
    try:
        return {"results": market_data.search(q)}
    except Exception as e:
        raise HTTPException(502, f"Search failed: {e}")


@app.get("/api/analyze")
def analyze(q: str = Query(..., min_length=1, max_length=80), horizon: str = config.DEFAULT_HORIZON,
            news: bool = True):
    """Full analysis for a company name or ticker."""
    try:
        result = engine.analyze(q, horizon, news)
    except market_data.TickerNotFound as e:
        raise HTTPException(404, str(e))
    except market_data.InsufficientData as e:
        raise HTTPException(422, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(502, f"Analysis failed: {type(e).__name__}: {e}")
    try:
        journal.record(result, "analyze")
    except OSError:
        pass
    return {**result, "in_watchlist": watchlist.contains(result["symbol"]),
            "position": portfolio.position(result["symbol"])}


@app.get("/api/news")
def news(symbol: str = Query(..., min_length=1, max_length=30), name: str = ""):
    """News sentiment only (uses the configured provider)."""
    return engine.clean(get_provider().analyze(symbol, name or symbol).to_dict())


# ---------------------------------------------------------------- lists & watchlist
class WatchItem(BaseModel):
    symbol: str
    name: str = ""


@app.get("/api/lists")
def lists():
    return {"lists": universe.lists()}


@app.get("/api/watchlist")
def get_watchlist():
    return {"items": watchlist.items()}


@app.post("/api/watchlist")
def add_watch(item: WatchItem):
    return {"items": watchlist.add(item.symbol, item.name)}


@app.delete("/api/watchlist/{symbol}")
def remove_watch(symbol: str):
    return {"items": watchlist.remove(symbol)}


# ---------------------------------------------------------------- scanner
class ScanRequest(BaseModel):
    list: str = "watchlist"
    horizon: str = config.DAILY_HORIZON
    news: bool = True


@app.post("/api/scan")
def start_scan(req: ScanRequest):
    try:
        return {"job": scanner.start(req.list, req.horizon, req.news)}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/scan/latest")
def latest_scan(list: str = "watchlist", horizon: str = config.DAILY_HORIZON):
    return {"result": scanner.latest(list, horizon)}


@app.get("/api/scan/{job_id}")
def scan_status(job_id: str):
    job = scanner.get(job_id)
    if not job:
        raise HTTPException(404, "unknown scan job")
    return engine.clean(job)


# ---------------------------------------------------------------- portfolio
class Holding(BaseModel):
    symbol: str
    qty: float
    avg_price: float
    name: str = ""


@app.get("/api/portfolio")
def get_portfolio(refresh: bool = False):
    h = portfolio.holdings(refresh)
    scan = scanner.latest("holdings", config.DAILY_HORIZON)
    return {**h, "scan": scan, "horizon": config.DAILY_HORIZON, "orders": angel_orders.status()}


@app.post("/api/portfolio")
def add_holding(h: Holding):
    try:
        return {"items": portfolio.add_manual(h.symbol, h.qty, h.avg_price, h.name)}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/portfolio/{symbol}")
def remove_holding(symbol: str):
    return {"items": portfolio.remove_manual(symbol)}


# ---------------------------------------------------------------- journal
@app.get("/api/journal")
def get_journal(limit: int = 300, symbol: Optional[str] = None):
    return engine.clean({"entries": journal.entries(limit, symbol), "stats": journal.stats()})


@app.post("/api/journal/score")
def score_journal():
    return journal.score_pending()


# ---------------------------------------------------------------- alerts & daily job
@app.get("/api/alerts")
def get_alerts(limit: int = 200):
    return {"alerts": alerts.recent(limit), "last_run": daily.last(),
            "notifications": {"desktop": config.DESKTOP_NOTIFICATIONS,
                              "telegram": bool(config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_CHAT_ID)},
            "daily": {"lists": config.DAILY_SCAN_LISTS, "horizon": config.DAILY_HORIZON},
            "news_stats": news_log.status(), "llm": llm_provider.status(),
            "telegram_commands": {"enabled": telegram_bot.enabled(), "switch": config.TELEGRAM_COMMANDS,
                                  "running": telegram_bot.running()}}


_daily_job = {"running": False}


@app.post("/api/alerts/run")
def run_daily():
    """Run the end-of-day job now (in the background)."""
    if _daily_job["running"]:
        return {"started": False, "reason": "already running"}

    def work():
        _daily_job["running"] = True
        try:
            daily.run()
        finally:
            _daily_job["running"] = False

    threading.Thread(target=work, daemon=True).start()
    return {"started": True}


@app.get("/api/alerts/status")
def daily_status():
    return {"running": _daily_job["running"], "last_run": daily.last()}


@app.post("/api/alerts/test")
def test_alert():
    return alerts.test()


# ---------------------------------------------------------------- momentum ranking
@app.get("/api/rank/latest")
def rank_latest(list: str = config.RANK_LIST):
    return engine.clean({"result": ranking.latest(list), "record": ranking.record()})


@app.post("/api/rank")
def rank_start(list: str = config.RANK_LIST):
    try:
        return {"job": ranking.start(list)}
    except KeyError as e:
        raise HTTPException(400, f"unknown list {e}")


@app.get("/api/rank/{job_id}")
def rank_status(job_id: str):
    job = ranking.get(job_id)
    if not job:
        raise HTTPException(404, "unknown ranking job")
    return engine.clean(job)


# ---------------------------------------------------------------- paper trading
@app.get("/api/paper")
def paper_summary():
    return engine.clean(paper.summary())


_paper_job = {"running": False, "error": None}


@app.post("/api/paper/update")
def paper_update():
    """Update both accounts from the latest saved scan and ranking (the daily job does this too)."""
    if _paper_job["running"]:
        return {"started": False, "reason": "already running"}

    _paper_job.update(running=True, error=None)

    def work():
        try:
            daily.paper_step()
        except Exception as e:
            _paper_job["error"] = f"{type(e).__name__}: {e}"
        finally:
            _paper_job["running"] = False

    threading.Thread(target=work, daemon=True).start()
    return {"started": True}


@app.get("/api/paper/status")
def paper_status():
    return dict(_paper_job)


@app.post("/api/paper/reset")
def paper_reset(account: Optional[str] = None):
    if account not in (None, "signals", "momentum"):
        raise HTTPException(400, "account must be signals or momentum")
    paper.reset(account)
    return engine.clean(paper.summary())


# ---------------------------------------------------------------- Angel One stop-loss orders (GTT)
class StopPreview(BaseModel):
    symbol: str
    trigger: float
    limit: Optional[float] = None
    qty: Optional[float] = None


class StopPlace(BaseModel):
    preview_id: str
    confirm: bool = False


@app.get("/api/orders")
def orders_list():
    try:
        return {"status": angel_orders.status(), "rules": angel_orders.rules()}
    except Exception as e:
        return {"status": angel_orders.status(), "rules": [], "error": str(e)}


@app.post("/api/orders/stoploss/preview")
def orders_preview(req: StopPreview):
    try:
        return angel_orders.preview(req.symbol, req.trigger, req.limit, req.qty)
    except (angel_orders.OrderError, angel_one.AngelError) as e:
        raise HTTPException(400, str(e))


@app.post("/api/orders/stoploss")
def orders_place(req: StopPlace):
    try:
        return angel_orders.place(req.preview_id, req.confirm)
    except (angel_orders.OrderError, angel_one.AngelError) as e:
        raise HTTPException(400, str(e))


@app.delete("/api/orders/{rule_id}")
def orders_cancel(rule_id: str, symbol: str):
    try:
        return angel_orders.cancel(rule_id, symbol)
    except (angel_orders.OrderError, angel_one.AngelError) as e:
        raise HTTPException(400, str(e))


if os.path.isdir(FRONTEND_DIR):
    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
