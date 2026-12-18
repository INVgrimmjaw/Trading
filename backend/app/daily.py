"""The end-of-day job: refresh data, scan your lists, raise alerts, score the journal.

    python -m app.daily                 # everything (what the scheduled task runs)
    python -m app.daily --no-notify     # same, without the desktop/Telegram message

Steps:
  1. merge the latest NSE announcements and insider trades into the local archives
  2. download the day's NSE delivery file and rebuild the delivery panel
  3. scan DAILY_SCAN_LISTS (default: watchlist, holdings, nifty50) on DAILY_HORIZON (30 days)
  4. compare with the previous run and send one alert summary
  5. rank RANK_LIST by momentum (Rank tab)
  6. update the two paper-trading accounts
  7. score journal entries whose horizon has passed
  8. re-measure the news score's edge (sets the news weight)

Progress goes to userdata/daily.log; a summary to userdata/daily_last.json.
Install as a weekday scheduled task with schedule_daily.ps1 (project root).
"""
import argparse
import logging
import sys
import time
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from . import alerts, config, journal, paper, portfolio, ranking, scanner, universe, userdata, watchlist
from .data import nse_delivery
from .news import filings, insider
from .news import log as news_log

log = logging.getLogger("signaldesk.daily")


def _setup_logging() -> None:
    if log.handlers:
        return
    log.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = logging.FileHandler(userdata.path("daily.log"), encoding="utf-8")
    fh.setFormatter(fmt)
    log.addHandler(fh)
    if sys.stdout is not None:   # pythonw has no console
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        log.addHandler(sh)


def step(name: str, fn, summary: Dict[str, Any]) -> Any:
    t0 = time.time()
    try:
        out = fn()
        summary["steps"][name] = {"ok": True, "seconds": round(time.time() - t0, 1)}
        return out
    except Exception as e:   # one failing step must not stop the rest
        log.exception("%s failed", name)
        summary["steps"][name] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        return None


def run(lists: Optional[List[str]] = None, horizon: Optional[str] = None, notify: bool = True) -> Dict[str, Any]:
    _setup_logging()
    lists = list(lists or config.DAILY_SCAN_LISTS)
    horizon = horizon or config.DAILY_HORIZON
    if horizon == "position" and config.PAPER_SIGNAL_LIST not in lists:
        lists.append(config.PAPER_SIGNAL_LIST)     # the paper account trades this list's signals
    summary: Dict[str, Any] = {"started": datetime.now().isoformat(timespec="seconds"), "lists": lists,
                               "horizon": horizon, "steps": {}}
    log.info("daily run: lists=%s horizon=%s", lists, horizon)

    n_new = step("announcements", lambda: filings.refresh(force=True), summary)
    log.info("announcements: %s new", n_new)
    n_ins = step("insider_trades", lambda: insider.refresh(force=True), summary)
    log.info("insider trades: %s new", n_ins)

    def delivery() -> int:
        nse_delivery.ensure(date.today() - timedelta(days=10))
        return nse_delivery.build_panel()
    log.info("delivery panel: %s days", step("delivery", delivery, summary))

    rows: Dict[str, Dict[str, Any]] = {}
    scans = {}
    for key in lists:
        def scan(key=key):
            items = universe.symbols_for(key)
            if not items:
                return {"count": 0, "errors": [], "rows": []}
            return scanner.run(key, horizon, include_news=True)
        res = step(f"scan:{key}", scan, summary)
        if res:
            for r in res["rows"]:
                rows.setdefault(r["symbol"], r)
            scans[key] = {"count": res["count"], "errors": len(res["errors"])}
            log.info("scan %s: %s stocks, %s errors", key, res["count"], len(res["errors"]))
    summary["scans"] = scans

    held = set(portfolio.symbols()) if "holdings" in lists else set()
    watched = {w["symbol"] for w in watchlist.items()} if "watchlist" in lists else set()
    al = step("alerts", lambda: alerts.run(list(rows.values()), held, watched, send=notify), summary)
    if al:
        summary["alerts"] = len(al["alerts"])
        summary["notified"] = al["notified"]
        log.info("alerts: %s (notified %s)", len(al["alerts"]), al["notified"])

    rk = step("ranking", lambda: ranking.compute(config.RANK_LIST), summary)
    if rk:
        top = [r["symbol"] for r in rk["rows"] if r.get("top")]
        log.info("ranking %s: top %s = %s", config.RANK_LIST, len(top), ", ".join(top))
    pp = step("paper", paper_step, summary)
    if pp:
        log.info("paper: %s", pp)

    js = step("journal", journal.score_pending, summary)
    log.info("journal: %s", js)
    ns = step("news_stats", news_log.evaluate, summary)
    if ns:
        log.info("news stats: n=%s edge=%s multiplier=%s", ns.get("n"), ns.get("edge"), ns.get("multiplier"))

    summary["finished"] = datetime.now().isoformat(timespec="seconds")
    userdata.write_json("daily_last.json", summary)
    log.info("done")
    return summary


def _fresh(as_of: Optional[str], days: int) -> bool:
    try:
        return (date.today() - date.fromisoformat(as_of)).days <= days
    except (TypeError, ValueError):
        return False


def paper_step() -> Dict[str, Any]:
    """Update the paper accounts from the saved 30-day scan of PAPER_SIGNAL_LIST and the latest ranking.
    Stale inputs (older than a few days) are ignored so a missed day never trades on old signals."""
    scan = scanner.latest(config.PAPER_SIGNAL_LIST, "position") or {}
    rows = [r for r in scan.get("rows", []) if _fresh(r.get("as_of"), 5)]
    rk = ranking.latest(config.RANK_LIST)
    if rk and not _fresh(rk.get("as_of"), 7):
        rk = None
    return paper.update(rows, rk)


def last() -> Optional[Dict[str, Any]]:
    return userdata.read_json("daily_last.json", None)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="End-of-day scan, alerts and journal scoring")
    ap.add_argument("--lists", help="comma-separated, e.g. watchlist,holdings,nifty50")
    ap.add_argument("--horizon", choices=list(config.HORIZONS))
    ap.add_argument("--no-notify", action="store_true")
    a = ap.parse_args(argv)
    s = run([x.strip() for x in a.lists.split(",")] if a.lists else None, a.horizon, not a.no_notify)
    failed = [k for k, v in s["steps"].items() if not v.get("ok")]
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
