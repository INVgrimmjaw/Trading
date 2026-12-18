"""NSE delivery percentage per stock per day.

Source: NSE's daily "security-wise delivery position" files (MTO_DDMMYYYY.DAT on
archives.nseindia.com), published each trading evening and available back to
the 2000s. Delivery % = shares delivered / shares traded; a high reading on a
rising day is read as accumulation, on a falling day as distribution.

Storage (backend/.cache/nse_delivery/):
  YYYYMMDD.csv.gz   one per trading day, "SYMBOL,PCT" for EQ series
  YYYYMMDD.csv.gz   containing "#none" marks a day with no file (holiday)
  panel.npy + panel.json   dates x symbols float32 matrix (about 35 MB) for fast history reads,
                           rebuilt by build_panel() (daily job and calibration)
"""
import gzip
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, Iterable, List, Optional

import numpy as np
import pandas as pd
import requests

from .. import config

MTO_URL = "https://archives.nseindia.com/archives/equities/mto/MTO_{:%d%m%Y}.DAT"
MISSING = "#none"
RETRY_AFTER = 30 * 60      # don't re-request a not-yet-published or failed day for 30 minutes
_misses: Dict[date, float] = {}
_panel_lock = threading.Lock()
_panel: Dict[str, object] = {}


def _dir() -> Path:
    d = config.CACHE_DIR / "nse_delivery"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _file(d: date) -> Path:
    return _dir() / f"{d:%Y%m%d}.csv.gz"


def parse_mto(text: str) -> Dict[str, float]:
    """Rows look like: 20,<sr>,<SYMBOL>,<SERIES>,<traded>,<delivered>,<pct>."""
    out: Dict[str, float] = {}
    for line in text.splitlines():
        parts = line.strip().split(",")
        if len(parts) >= 7 and parts[0] == "20" and parts[3].strip() == "EQ":
            try:
                out[parts[2].strip()] = float(parts[6])
            except ValueError:
                continue
    return out


def _write_day(d: date, data: Optional[Dict[str, float]]) -> None:
    body = MISSING if data is None else "\n".join(f"{k},{v:g}" for k, v in data.items())
    with gzip.open(_file(d), "wt", encoding="utf-8") as f:
        f.write(body)


def load_day(d: date) -> Optional[Dict[str, float]]:
    """Cached day: dict, {} for a holiday, None if not downloaded yet."""
    p = _file(d)
    if not p.is_file():
        return None
    try:
        with gzip.open(p, "rt", encoding="utf-8") as f:
            text = f.read()
    except (OSError, EOFError):
        return None
    if text.startswith(MISSING):
        return {}
    out = {}
    for line in text.splitlines():
        sym, _, pct = line.partition(",")
        try:
            out[sym] = float(pct)
        except ValueError:
            continue
    return out


def fetch_day(d: date, today: Optional[date] = None) -> str:
    """Download one day if not cached. Returns 'cached', 'ok', 'holiday', 'pending' or 'error'."""
    if _file(d).is_file():
        return "cached"
    if time.time() - _misses.get(d, 0) < RETRY_AFTER:
        return "skipped"
    today = today or date.today()
    try:
        r = requests.get(MTO_URL.format(d), headers={"User-Agent": config.HTTP_USER_AGENT}, timeout=20)
    except requests.RequestException:
        _misses[d] = time.time()
        return "error"
    if r.status_code == 404:
        # Not published: a holiday, or today's file is not out yet (published in the evening).
        if (today - d).days > 3:
            _write_day(d, None)
            return "holiday"
        _misses[d] = time.time()
        return "pending"
    data = parse_mto(r.content.decode("latin-1")) if r.status_code == 200 else {}
    if not data:
        _misses[d] = time.time()
        return "error"
    _write_day(d, data)
    return "ok"


def business_days(start: date, end: date) -> List[date]:
    return [d.date() for d in pd.bdate_range(start, end)]


def ensure(start: date, end: Optional[date] = None, workers: int = 4) -> Dict[str, int]:
    """Download every missing trading day in [start, end]."""
    end = end or date.today()
    todo = [d for d in business_days(start, end) if not _file(d).is_file()]
    counts: Dict[str, int] = {}
    if not todo:
        return counts
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for status in ex.map(fetch_day, todo):
            counts[status] = counts.get(status, 0) + 1
    return counts


def build_panel() -> int:
    """Rebuild the dates x symbols matrix from all cached day files. Returns trading days."""
    files = sorted(_dir().glob("*.csv.gz"))
    days: List[date] = []
    rows: List[Dict[str, float]] = []
    for p in files:
        d = date(int(p.name[:4]), int(p.name[4:6]), int(p.name[6:8]))
        data = load_day(d)
        if data:
            days.append(d)
            rows.append(data)
    symbols = sorted({s for r in rows for s in r})
    col = {s: i for i, s in enumerate(symbols)}
    mat = np.full((len(days), len(symbols)), np.nan, dtype=np.float32)
    for i, r in enumerate(rows):
        for s, v in r.items():
            mat[i, col[s]] = v
    with _panel_lock:
        _panel.clear()
        np.save(_dir() / "panel.npy", mat)
        (_dir() / "panel.json").write_text(json.dumps({"dates": [d.isoformat() for d in days],
                                                       "symbols": symbols}), encoding="utf-8")
        _panel.clear()
    return len(days)


def _load_panel() -> Optional[Dict[str, object]]:
    with _panel_lock:
        if _panel:
            return _panel
        meta_p, mat_p = _dir() / "panel.json", _dir() / "panel.npy"
        if not (meta_p.is_file() and mat_p.is_file()):
            return None
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
        _panel.update({"dates": pd.DatetimeIndex(meta["dates"]),
                       "col": {s: i for i, s in enumerate(meta["symbols"])},
                       "mat": np.load(mat_p)})
        return _panel


def panel_frame(symbols: Iterable[str]) -> pd.DataFrame:
    """Dates x requested symbols (NSE symbols without .NS) from the panel."""
    p = _load_panel()
    if not p:
        return pd.DataFrame()
    cols = {s: p["col"][s] for s in symbols if s in p["col"]}
    data = {s: np.asarray(p["mat"][:, i], dtype=float) for s, i in cols.items()}
    return pd.DataFrame(data, index=p["dates"])


def series(nse_symbol: str, recent_days: int = 120) -> pd.Series:
    """Delivery % history for one NSE symbol: the panel plus the latest cached days."""
    s = panel_frame([nse_symbol]).get(nse_symbol, pd.Series(dtype=float))
    today = date.today()
    recent = {}
    for d in business_days(today - timedelta(days=recent_days), today):
        data = load_day(d)
        if data and nse_symbol in data:
            recent[pd.Timestamp(d)] = data[nse_symbol]
    if recent:
        s = pd.concat([s, pd.Series(recent, dtype=float)])
        s = s[~s.index.duplicated(keep="last")].sort_index()
    return s.dropna()


def for_symbol(symbol: str) -> Optional[pd.Series]:
    """Delivery series for a Yahoo-style NSE symbol (TCS.NS), refreshing recent days. None if not NSE."""
    if not config.DELIVERY_SIGNAL or not symbol.upper().endswith(".NS"):
        return None
    try:
        ensure(date.today() - timedelta(days=45))
    except Exception:
        pass   # offline: use what is cached
    s = series(symbol.upper()[:-3])
    return s if len(s) else None
