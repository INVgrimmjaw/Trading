"""Market data access with a small in-memory cache.

Prices come from Angel One SmartAPI for NSE/BSE symbols and Indian indices when
its credentials are set (official exchange candles), and from Yahoo Finance for
everything else. Yahoo is also the fallback, the name search, the source of
split/bonus dates used to adjust Angel's raw prices, and a second opinion on the
latest close. Every history carries meta["data_source"] describing all of this.
"""
import re
import threading
import time
from datetime import date, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import yfinance as yf

from .. import config
from . import angel_one

_cache: Dict[Any, Tuple[float, Any]] = {}
_lock = threading.Lock()

OHLC = ["Open", "High", "Low", "Close"]
GAP_LIMIT = 0.30        # an overnight move this large is flagged as a possible unadjusted corporate action
GAP_RECENT = 260        # gaps within ~a year also distort the current indicators


class TickerNotFound(Exception):
    pass


class InsufficientData(Exception):
    pass


def _cached(key: Any, ttl: float, fn: Callable[[], Any]) -> Any:
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    value = fn()
    with _lock:
        _cache[key] = (now, value)
    return value


def _d(ts: Any) -> str:
    return pd.Timestamp(ts).strftime("%Y-%m-%d")


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------
_ALLOWED_TYPES = {"EQUITY", "ETF", "INDEX"}


def search(query: str, limit: int = 8) -> List[Dict[str, str]]:
    """Company name / ticker -> candidate listings (Yahoo Finance search)."""
    query = query.strip()
    if not query:
        return []

    def run() -> List[Dict[str, str]]:
        res = yf.Search(query, max_results=limit, news_count=0)
        out = []
        for q in res.quotes:
            if q.get("quoteType") not in _ALLOWED_TYPES or not q.get("symbol"):
                continue
            out.append({
                "symbol": q["symbol"],
                "name": q.get("longname") or q.get("shortname") or q["symbol"],
                "exchange": q.get("exchDisp") or q.get("exchange") or "",
                "type": q.get("quoteType", ""),
            })
        return out

    return _cached(("search", query.lower(), limit), 3600, run)


_TICKER_RE = re.compile(r"^[\^A-Za-z0-9][A-Za-z0-9.\-=^&]{0,19}$")


def _angel_nse_listing(upper: str) -> Optional[Dict[str, str]]:
    """A bare NSE symbol (e.g. TMPV) that Angel One lists, when Yahoo search can't help."""
    if not angel_one.available() or "." in upper or upper.startswith("^"):
        return None
    try:
        hit = angel_one.lookup(f"{upper}.NS")
    except Exception:
        return None
    return {"symbol": f"{upper}.NS", "name": upper, "exchange": "NSE", "type": "EQUITY"} if hit else None


def resolve(query: str) -> Dict[str, str]:
    """Pick the listing a free-text query refers to.

    Order: exact symbol match in search results, explicit ticker with an exchange
    suffix (e.g. TCS.NS), then the top equity search hit. If search fails or finds
    nothing, a bare NSE symbol known to Angel One resolves to SYMBOL.NS.
    """
    query = query.strip()
    if not query:
        raise TickerNotFound("Empty query")
    search_error: Optional[str] = None
    try:
        candidates = search(query)
    except Exception as e:
        candidates, search_error = [], f"{type(e).__name__}"
    upper = query.upper()
    for c in candidates:
        if c["symbol"].upper() == upper:
            return c
    if _TICKER_RE.match(query) and ("." in query or query.startswith("^")):
        return {"symbol": upper, "name": upper, "exchange": "", "type": ""}
    for c in candidates:
        if c["type"] == "EQUITY":
            return c
    if candidates:
        return candidates[0]
    if _TICKER_RE.match(query):
        return _angel_nse_listing(upper) or {"symbol": upper, "name": upper, "exchange": "", "type": ""}
    if search_error:
        raise TickerNotFound(f"Name search is unavailable right now ({search_error}). "
                             "Try the ticker instead, e.g. RELIANCE.NS or AAPL.")
    raise TickerNotFound(f"No listing found for '{query}'")


# ---------------------------------------------------------------------------
# Price history
# ---------------------------------------------------------------------------
def _clean(df: pd.DataFrame) -> pd.DataFrame:
    df = df[["Open", "High", "Low", "Close", "Volume"]].copy()
    idx = pd.DatetimeIndex(df.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    df.index = idx.normalize()
    df = df[~df.index.duplicated(keep="last")].sort_index()
    df = df.dropna(subset=OHLC)
    df = df[(df["Close"] > 0) & (df["High"] >= df["Low"])]
    df["Volume"] = df["Volume"].fillna(0)
    return df


def _period_start(period: str) -> date:
    today = angel_one.today_ist()
    p = period.strip().lower()
    if p == "ytd":
        return date(today.year, 1, 1)
    m = re.fullmatch(r"(\d+)(d|wk|mo|y)", p)
    if not m:
        return date(2000, 1, 1)   # "max" and anything unrecognised
    days = {"d": 1, "wk": 7, "mo": 31, "y": 366}[m.group(2)] * int(m.group(1))
    return today - timedelta(days=days)


def _yahoo_frame(symbol: str, period: Optional[str], start: Optional[str]
                 ) -> Tuple[pd.DataFrame, pd.Series, Dict[str, Any]]:
    """Yahoo daily bars (split and dividend adjusted), split events, listing metadata."""
    t = yf.Ticker(symbol)
    if start:
        df = t.history(start=start, interval="1d", auto_adjust=True)
    else:
        df = t.history(period=period, interval="1d", auto_adjust=True)
    meta = dict(getattr(t, "history_metadata", {}) or {})
    if df is None or df.empty:
        raise TickerNotFound(f"No price data for {symbol}")
    splits = pd.Series(dtype=float)
    if "Stock Splits" in df.columns:
        splits = df["Stock Splits"].astype(float)
        splits = splits[splits > 0]
        idx = pd.DatetimeIndex(splits.index)
        splits.index = (idx.tz_localize(None) if idx.tz is not None else idx).normalize()
    return _clean(df), splits, meta


STEP_SCAN = 0.08   # day-over-day change in log(ref/raw) that marks a candidate event
STEP_MIN = 0.05    # smallest level shift treated as a split / bonus


def _jump_near(df: pd.DataFrame, d: pd.Timestamp, target: float) -> Tuple[int, float]:
    """Bar within one session of `d` whose overnight log move is closest to `target`."""
    i = int(df.index.searchsorted(d))
    best_k, best_jump = -1, float("nan")
    for k in (i - 1, i, i + 1):
        if 1 <= k < len(df):
            jump = float(np.log(df["Close"].iat[k - 1] / df["Open"].iat[k]))
            if best_k < 0 or abs(jump - target) < abs(best_jump - target):
                best_k, best_jump = k, jump
    return best_k, best_jump


def _level_shift(raw: pd.DataFrame, ref: pd.DataFrame, d: pd.Timestamp) -> Optional[float]:
    """Change in log(ref / raw) across `d`: medians of 5 shared sessions each side."""
    common = raw.index.intersection(ref.index)
    j = int(common.searchsorted(d))
    if j < 1 or j >= len(common):
        return None
    r = np.log(ref.loc[common, "Close"].to_numpy() / raw.loc[common, "Close"].to_numpy())
    return float(np.median(r[j:j + 5]) - np.median(r[max(0, j - 5):j]))


def adjust_raw_prices(raw: pd.DataFrame, ref: Optional[pd.DataFrame],
                      splits: Optional[pd.Series]) -> Tuple[pd.DataFrame, List[Dict[str, Any]]]:
    """Back-adjust raw exchange prices (Angel One) for splits and bonus issues.

    ref: an adjusted series of the same stock (Yahoo); splits: its split list
    (ratio = new shares per old share). Candidate events are the listed splits
    plus every day where ref/raw shifts. The size of each adjustment is measured
    from that shift, not taken from the list: Yahoo lists Bajaj Finance's June
    2025 4:1 bonus + 1:2 split as 2.0 though its prices are adjusted by 10.
    An adjustment is applied only where the raw series itself jumps by that
    amount, so data that is already adjusted is left alone.
    """
    out = raw.copy()
    events: List[Dict[str, Any]] = []
    if out.empty:
        return out, events
    have_ref = ref is not None and not ref.empty
    cands: Dict[pd.Timestamp, Optional[float]] = {}
    if splits is not None:
        for d, ratio in splits.items():
            ratio = float(ratio)
            if np.isfinite(ratio) and ratio > 0 and abs(np.log(ratio)) >= 0.02:
                cands[pd.Timestamp(d)] = ratio
    if have_ref:
        common = out.index.intersection(ref.index)
        if len(common) >= 10:
            r = pd.Series(np.log(ref.loc[common, "Close"].to_numpy() / out.loc[common, "Close"].to_numpy()),
                          index=common)
            for d in r.index[r.diff().abs() > STEP_SCAN]:
                if not any(abs((d - c).days) <= 5 for c in cands):
                    cands[d] = None

    vol = out.columns.get_loc("Volume")
    ohlc = out.columns.get_indexer(OHLC)
    for d in sorted(cands):
        listed = cands[d]
        shift = _level_shift(out, ref, d) if have_ref else None
        factor = None
        if shift is not None and abs(shift) >= STEP_MIN:
            k, jump = _jump_near(out, d, shift)
            if k > 0 and abs(jump - shift) < 0.5 * abs(shift):
                factor = listed if listed and abs(np.log(listed) - shift) < 0.03 else float(np.exp(shift))
        elif listed:   # no shift against ref: either both are adjusted, or neither is
            k, jump = _jump_near(out, d, float(np.log(listed)))
            if k > 0 and abs(jump - np.log(listed)) < 0.5 * abs(np.log(listed)):
                factor = listed
        if factor:
            out.iloc[:k, ohlc] /= factor
            out.iloc[:k, vol] = out.iloc[:k, vol] * factor
            events.append({"date": _d(out.index[k]), "ratio": round(factor, 4), "applied": True,
                           "listed_ratio": listed})
        elif listed:
            events.append({"date": _d(d), "ratio": listed, "applied": False, "listed_ratio": listed})
    return out, events


def gap_warnings(df: pd.DataFrame, max_items: int = 2) -> List[str]:
    """Overnight moves of 30%+ (most recent first): possibly an unadjusted split, bonus or
    demerger. Neither source adjusts demergers (e.g. Tata Motors, Oct 2025)."""
    move = (df["Open"] / df["Close"].shift(1) - 1).dropna()
    big = move[move.abs() >= GAP_LIMIT]
    out = []
    for d, m in list(big.items())[-max_items:][::-1]:
        recent = d >= df.index[max(0, len(df) - GAP_RECENT)]
        out.append(f"Price gapped {m * 100:+.0f}% at the open on {_d(d)}. If that was a split, bonus or "
                   "demerger the data source did not adjust for, "
                   + ("indicators, patterns and the backtest around that date are distorted."
                      if recent else "this stock's backtest and replay results include a false jump."))
    return out


def cross_check(primary: pd.DataFrame, other: pd.DataFrame,
                tolerance: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """Compare the last completed session's close in both sources."""
    tolerance = config.CROSS_CHECK_TOLERANCE if tolerance is None else tolerance
    common = primary.index.intersection(other.index)
    done = common[common < pd.Timestamp(angel_one.today_ist())]
    common = done if len(done) else common
    if not len(common):
        return None
    d = common[-1]
    a, b = float(primary.at[d, "Close"]), float(other.at[d, "Close"])
    diff = a / b - 1
    return {"against": "Yahoo Finance", "date": _d(d), "primary": a, "other": b,
            "diff_pct": diff, "ok": bool(abs(diff) <= tolerance), "tolerance": tolerance}


def _yahoo_history(symbol: str, period: str, start: Optional[str]) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    df, _, meta = _yahoo_frame(symbol, None if start else period, start)
    meta["data_source"] = {
        "provider": "yahoo", "label": "Yahoo Finance", "exchange": meta.get("exchangeName", ""),
        "adjusted": "splits, bonuses and dividends", "splits": [], "cross_check": None,
        "warnings": gap_warnings(df), "fallback_reason": None,
    }
    return df, meta


def _angel_history(symbol: str, period: str, start: Optional[str]) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    hit = angel_one.lookup(symbol)
    if not hit:
        raise angel_one.AngelError(f"{symbol} is not in Angel One's instrument list", "LOOKUP")
    exch, token, angel_symbol = hit
    start_d = date.fromisoformat(start[:10]) if start else _period_start(period)
    raw = _clean(angel_one.daily_history(exch, token, start_d))

    warnings: List[str] = []
    y_df: Optional[pd.DataFrame] = None
    y_splits = pd.Series(dtype=float)
    y_meta: Dict[str, Any] = {}
    try:
        y_df, y_splits, y_meta = _yahoo_frame(symbol, None, start_d.isoformat())
    except Exception:
        warnings.append("Yahoo Finance was unreachable, so Angel One prices could not be adjusted for "
                        "splits/bonus issues or cross-checked. Watch the chart for sudden jumps.")
    df, splits = adjust_raw_prices(raw, y_df, y_splits)
    warnings += gap_warnings(df)
    cc = cross_check(df, y_df) if y_df is not None else None
    if cc and not cc["ok"]:
        warnings.append(f"Angel One's close on {cc['date']} ({cc['primary']:.2f}) differs from Yahoo Finance "
                        f"({cc['other']:.2f}) by {cc['diff_pct'] * 100:+.2f}%. Prices follow Angel One "
                        "(exchange data).")
    meta = dict(y_meta)
    meta.setdefault("currency", "INR")
    meta.setdefault("fullExchangeName", exch)
    meta["data_source"] = {
        "provider": "angel", "label": f"Angel One SmartAPI ({exch})", "exchange": exch,
        "symbol": angel_symbol, "token": token, "adjusted": "splits and bonus issues",
        "splits": splits, "cross_check": cc, "warnings": warnings, "fallback_reason": None,
    }
    return df, meta


def _use_angel(symbol: str) -> bool:
    return config.MARKET_DATA_PROVIDER == "auto" and angel_one.available() and angel_one.supports(symbol)


def get_history(symbol: str, period: Optional[str] = None,
                start: Optional[str] = None) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    """Daily OHLCV and listing metadata (incl. meta["data_source"]). `start` overrides `period`."""
    period = period or config.HISTORY_PERIOD

    def run() -> Tuple[pd.DataFrame, Dict[str, Any]]:
        if _use_angel(symbol):
            try:
                return _angel_history(symbol, period, start)
            except Exception as e:   # login, rate limit, network, unknown symbol: fall back
                reason = str(e) if isinstance(e, angel_one.AngelError) else type(e).__name__
            df, meta = _yahoo_history(symbol, period, start)
            meta["data_source"]["fallback_reason"] = reason
            meta["data_source"]["warnings"].insert(
                0, f"Angel One data unavailable ({reason}); these are Yahoo Finance prices.")
            return df, meta
        return _yahoo_history(symbol, period, start)

    return _cached(("hist", symbol, start or period), config.CACHE_TTL_SECONDS, run)


def provider_status() -> Dict[str, Any]:
    angel = angel_one.status()
    return {"mode": config.MARKET_DATA_PROVIDER,
            "india": "Angel One SmartAPI" if angel["configured"] else "Yahoo Finance",
            "other": "Yahoo Finance", "angel": angel}


_BENCHMARKS = [
    ((".NS", ".BO"), "^NSEI", "NIFTY 50"),
    ((".L",), "^FTSE", "FTSE 100"),
    ((".T",), "^N225", "Nikkei 225"),
    ((".HK",), "^HSI", "Hang Seng"),
    ((".TO", ".V"), "^GSPTSE", "S&P/TSX"),
    ((".AX",), "^AXJO", "ASX 200"),
    ((".DE", ".F"), "^GDAXI", "DAX"),
    ((".PA",), "^FCHI", "CAC 40"),
]


def benchmark_for(symbol: str) -> Tuple[str, str]:
    s = symbol.upper()
    for suffixes, idx, name in _BENCHMARKS:
        if s.endswith(suffixes):
            return idx, name
    return "^GSPC", "S&P 500"
