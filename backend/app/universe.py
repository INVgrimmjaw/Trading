"""Stock lists: NSE indices (Nifty 50 / 100 / 200), the US calibration basket,
and your own lists (watchlist, holdings) resolved through userdata.

Index members come from NSE's published constituent files, cached for 7 days,
with a bundled snapshot (app/data/index_snapshot.json) when offline.
"""
import csv
import io
import json
import time
from pathlib import Path
from typing import Dict, List

import requests

from . import config

INDEX_FILES = {"nifty50": "ind_nifty50list.csv", "nifty100": "ind_nifty100list.csv",
               "nifty200": "ind_nifty200list.csv"}
INDEX_LABELS = {"nifty50": "Nifty 50", "nifty100": "Nifty 100", "nifty200": "Nifty 200"}
INDEX_URL = "https://archives.nseindia.com/content/indices/{file}"
SNAPSHOT = Path(__file__).parent / "data" / "index_snapshot.json"
MAX_AGE = 7 * 24 * 3600

# 50 US large caps listed since before 2013, across sectors (calibration basket).
US_LARGE_CAPS = [
    "AAPL", "MSFT", "AMZN", "GOOGL", "META", "NVDA", "JPM", "JNJ", "XOM", "PG", "KO", "WMT", "HD", "BAC", "PFE",
    "INTC", "CSCO", "DIS", "CVX", "MRK", "V", "MA", "UNH", "PEP", "COST", "ABT", "TMO", "MCD", "NKE", "ORCL",
    "ADBE", "CRM", "TXN", "QCOM", "AMGN", "HON", "CAT", "IBM", "GS", "MS", "C", "WFC", "LOW", "SBUX", "MMM",
    "BA", "GE", "T", "VZ", "LMT",
]


def _parse(text: str) -> List[Dict[str, str]]:
    rows = csv.DictReader(io.StringIO(text))
    return [{"symbol": r["Symbol"].strip(), "name": r["Company Name"].strip(), "industry": r["Industry"].strip()}
            for r in rows if r.get("Symbol")]


def _snapshot(key: str) -> List[Dict[str, str]]:
    data = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    return data["lists"].get(key, [])


def index_members(key: str) -> List[Dict[str, str]]:
    """[{symbol: 'RELIANCE.NS', name, industry}] for nifty50 / nifty100 / nifty200."""
    if key not in INDEX_FILES:
        raise KeyError(key)
    cache = config.CACHE_DIR / f"index_{key}.csv"
    rows: List[Dict[str, str]] = []
    if cache.is_file() and time.time() - cache.stat().st_mtime < MAX_AGE:
        rows = _parse(cache.read_text(encoding="utf-8-sig"))
    if not rows:
        try:
            r = requests.get(INDEX_URL.format(file=INDEX_FILES[key]),
                             headers={"User-Agent": config.HTTP_USER_AGENT}, timeout=20)
            r.raise_for_status()
            text = r.content.decode("utf-8-sig")
            rows = _parse(text)
            if len(rows) >= 40:
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_text(text, encoding="utf-8")
        except Exception:
            rows = []
        if not rows and cache.is_file():
            rows = _parse(cache.read_text(encoding="utf-8-sig"))
        if not rows:
            rows = _snapshot(key)
    return [{**r, "symbol": f"{r['symbol']}.NS"} for r in rows]


def symbols_for(key: str) -> List[Dict[str, str]]:
    """Members of any list: an index key, 'watchlist' or 'holdings'."""
    if key in INDEX_FILES:
        return index_members(key)
    if key == "watchlist":
        from . import watchlist
        return [{"symbol": w["symbol"], "name": w.get("name", w["symbol"])} for w in watchlist.items()]
    if key == "holdings":
        from . import portfolio
        seen: Dict[str, str] = {}
        for h in portfolio.holdings()["items"]:
            seen.setdefault(h["symbol"], h.get("name") or h["symbol"])
        return [{"symbol": k, "name": v} for k, v in seen.items()]
    raise KeyError(f"unknown list '{key}'")


def lists() -> List[Dict[str, object]]:
    out: List[Dict[str, object]] = []
    for key, label in (("watchlist", "My watchlist"), ("holdings", "My holdings")):
        try:
            n = len(symbols_for(key))
        except Exception:
            n = 0
        out.append({"key": key, "label": label, "count": n})
    for key, label in INDEX_LABELS.items():
        try:
            n = len(index_members(key))
        except Exception:
            n = 0
        out.append({"key": key, "label": label, "count": n})
    return out
