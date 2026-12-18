"""Run the full analysis over a list (watchlist, holdings, Nifty 50/100/200) and
rank the results. Scans run in a background thread with progress; the latest
result per list and horizon is saved to userdata/scans/ and every verdict is
recorded in the prediction journal (source "scan")."""
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from . import config, engine, journal, universe, userdata

_jobs: Dict[str, Dict[str, Any]] = {}
_lock = threading.Lock()
ORDER = {"STRONG BUY": 0, "BUY": 1, "HOLD": 2, "SELL": 3, "STRONG SELL": 4}


def row_from(r: Dict[str, Any]) -> Dict[str, Any]:
    v, p, pr = r["verdict"], r["plan"], r["price"]
    lp = p["long"]
    ev = r.get("events") or {}
    return {
        "symbol": r["symbol"], "name": r.get("name"), "currency": r.get("currency"), "as_of": r["as_of"],
        "price": pr["last"], "change_pct": pr["change_pct"], "vol_ratio": pr.get("vol_ratio"),
        "action": v["action"], "score": v["score"], "confidence": v["confidence"],
        "confidence_label": v["confidence_label"],
        "entry_zone": lp["entry_zone"], "stop": lp["stop_loss"],
        "t1": lp["targets"][0]["price"] if lp.get("targets") else None,
        "buy_trigger": p["triggers"]["buy"], "sell_trigger": p["triggers"]["sell"],
        "trailing": p["trailing_stop"]["long"],
        "results_date": ev.get("results_date"), "results_in_horizon": bool(ev.get("within_horizon")),
        "warnings": len(v.get("warnings") or []),
        "regime": (r.get("regime") or {}).get("key"),
        "delivery_pct": (r.get("delivery") or {}).get("last_pct"),
        "news": (r.get("news") or {}).get("label") if (r.get("news") or {}).get("available") else None,
        "source": (r.get("data_source") or {}).get("provider"),
        "atr": pr.get("atr"),
        "rules": {k: (p.get("rules") or {}).get(k) for k in ("stop_mult", "target_r", "max_hold", "trail_mult")},
        "fund_quality": (r.get("fundamentals") or {}).get("quality"),
        "fund_flags": [x["text"] for x in (r.get("fundamentals") or {}).get("flags", []) if x["level"] == "red"],
        "insider": (r.get("insider") or {}).get("label"),
        "insider_net": (r.get("insider") or {}).get("net_value"),
    }


def _file(list_key: str, horizon: str) -> str:
    return f"scans/{list_key}_{horizon}.json"


def run(list_key: str, horizon: str = config.DAILY_HORIZON, include_news: bool = True,
        progress: Optional[Callable[[int, int], None]] = None, record: bool = True,
        symbols: Optional[List[Dict[str, str]]] = None) -> Dict[str, Any]:
    """Synchronous scan. Returns {list, horizon, rows, errors, results (full analyses)}."""
    items = symbols if symbols is not None else universe.symbols_for(list_key)
    started = datetime.now()
    rows, errors, results = [], [], []
    total, done = len(items), 0
    with ThreadPoolExecutor(max_workers=max(1, config.SCAN_WORKERS)) as ex:
        futs = {ex.submit(engine.analyze, it["symbol"], horizon, include_news): it for it in items}
        for f in as_completed(futs):
            it = futs[f]
            try:
                res = f.result()
                results.append(res)
                rows.append(row_from(res))
            except Exception as e:
                errors.append({"symbol": it["symbol"], "error": f"{type(e).__name__}: {e}"})
            done += 1
            if progress:
                progress(done, total)
    rows.sort(key=lambda x: (ORDER.get(x["action"], 9), -(x["score"] or 0)))
    out = {"list": list_key, "horizon": horizon, "started": started.isoformat(timespec="seconds"),
           "finished": datetime.now().isoformat(timespec="seconds"), "count": len(rows),
           "rows": rows, "errors": errors,
           "summary": {a: sum(1 for x in rows if x["action"] == a) for a in ORDER}}
    userdata.write_json(_file(list_key, horizon), out)
    if record:
        journal.record_many(results, "scan")
    return {**out, "results": results}


def start(list_key: str, horizon: str = config.DAILY_HORIZON, include_news: bool = True) -> str:
    """Start a background scan; poll get(job_id)."""
    if list_key not in {x["key"] for x in universe.lists()}:
        raise ValueError(f"unknown list {list_key}")
    if horizon not in config.HORIZONS:
        raise ValueError(f"unknown horizon {horizon}")
    with _lock:
        for j in _jobs.values():
            if j["list"] == list_key and j["horizon"] == horizon and j["status"] == "running":
                return j["id"]
        jid = uuid.uuid4().hex[:10]
        job = {"id": jid, "list": list_key, "horizon": horizon, "status": "running", "done": 0, "total": 0,
               "started": time.time(), "error": None}
        _jobs[jid] = job

    def progress(d: int, t: int) -> None:
        job.update(done=d, total=t)

    def work() -> None:
        try:
            res = run(list_key, horizon, include_news, progress)
            job.update(status="done", count=res["count"], errors=len(res["errors"]))
        except Exception as e:
            job.update(status="error", error=f"{type(e).__name__}: {e}")
        job["finished"] = time.time()

    threading.Thread(target=work, daemon=True).start()
    return jid


def get(job_id: str) -> Optional[Dict[str, Any]]:
    j = _jobs.get(job_id)
    if not j:
        return None
    out = dict(j)
    if j["status"] == "done":
        out["result"] = latest(j["list"], j["horizon"])
    return out


def latest(list_key: str, horizon: str) -> Optional[Dict[str, Any]]:
    return userdata.read_json(_file(list_key, horizon), None)
