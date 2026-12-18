"""Momentum ranking: which stocks in a list are strongest relative to the rest.

Buying the recent relative winners and rebalancing monthly ("cross-sectional
momentum") is one of the best-documented effects in stock markets, and it fits a
30-day horizon. Four ways of measuring momentum are tested, each with and
without a trend filter (price above its 200-day average):

  mom_12_1       return over the last 12 months, skipping the most recent month
  mom_6_1        the same over 6 months
  mom_3          return over the last 3 months
  risk_adj_12_1  mom_12_1 divided by the stock's volatility (steadier climbs rank higher)

Backtest (python -m app.ranking --backtest, writes app/analysis/ranking.json):
equal-weight the top N at each month-end close, hold one month, 0.1% cost per side
on the shares that change. Same discipline as the signal calibration: pick the
measure on 2014-2020, keep it only if it also beats an equal-weight portfolio of
the whole list on 2021-2024, then report 2025 onwards untouched.

Caveat: the list is today's Nifty 200, so stocks that fell out of the index are
missing from history (survivorship bias). It flatters every strategy, momentum
included; the comparison with the equal-weight list shares the same bias.

Live ranking (Rank tab, daily job): rank today's list members by the chosen
measure; saved to userdata/ranking_{list}.json.
"""
import argparse
import json
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import numpy as np
import pandas as pd

from . import config, universe, userdata

RECORD_FILE = Path(__file__).parent / "analysis" / "ranking.json"
VARIANTS = {
    "mom_12_1": "12-month return, skipping the last month",
    "mom_6_1": "6-month return, skipping the last month",
    "mom_3": "3-month return",
    "risk_adj_12_1": "12-month return (skipping the last month) per unit of volatility",
}
DEFAULT = {"variant": "mom_12_1", "trend_filter": True}
FIT = ("2014-01-01", "2020-12-31")
VALIDATE = ("2021-01-01", "2024-12-31")
OOS_START = "2025-01-01"
DATA_START = "2013-01-01"
MIN_BARS = 260
_jobs: Dict[str, Dict[str, Any]] = {}
_lock = threading.Lock()


# --------------------------------------------------------------------------- factors
def factors(close: pd.DataFrame) -> Dict[str, pd.DataFrame]:
    """Each measure for every date and stock (rows: dates, columns: symbols)."""
    c = close
    r21, r63, r126, r252 = (c.shift(21), c.shift(63), c.shift(126), c.shift(252))
    daily = c.pct_change(fill_method=None)
    vol = daily.rolling(252, min_periods=200).std() * np.sqrt(252)
    m121 = r21 / r252 - 1
    return {
        "mom_12_1": m121,
        "mom_6_1": r21 / r126 - 1,
        "mom_3": c / r63 - 1,
        "risk_adj_12_1": m121 / vol.replace(0, np.nan),
        "_vol": vol,
        "_above_200d": c > c.rolling(200, min_periods=200).mean(),
        "_bars": c.notna().cumsum(),
    }


def pick(fac: Dict[str, pd.DataFrame], day: pd.Timestamp, variant: str, trend_filter: bool,
         top_n: int) -> List[str]:
    s = fac[variant].loc[day]
    ok = s.notna() & (fac["_bars"].loc[day] >= MIN_BARS)
    if trend_filter:
        ok &= fac["_above_200d"].loc[day].fillna(False).astype(bool)
    return s[ok].sort_values(ascending=False).index[:top_n].tolist()


def month_ends(index: pd.DatetimeIndex, start: str, end: Optional[str]) -> List[pd.Timestamp]:
    s = pd.Series(index, index=index)
    me = s.groupby([index.year, index.month]).max().tolist()
    lo = pd.Timestamp(start)
    hi = pd.Timestamp(end) if end else index[-1]
    return [d for d in me if lo <= d <= hi]


# --------------------------------------------------------------------------- backtest
def backtest(close: pd.DataFrame, fac: Dict[str, pd.DataFrame], variant: str, trend_filter: bool,
             top_n: int, start: str, end: Optional[str], cost: float = config.COST_PER_SIDE) -> Dict[str, Any]:
    """Monthly rebalanced top-N portfolio vs an equal-weight portfolio of every eligible stock."""
    dates = month_ends(close.index, start, end)
    if end is None and dates and dates[-1] != close.index[-1]:
        dates.append(close.index[-1])          # include the current partial month
    held: List[str] = []
    rows = []
    for d0, d1 in zip(dates[:-1], dates[1:]):
        picks = pick(fac, d0, variant, trend_filter, top_n)
        elig = fac["_bars"].loc[d0] >= MIN_BARS
        fwd = close.loc[d1] / close.loc[d0] - 1
        if not picks:
            continue
        port = float(fwd[picks].fillna(0).mean())
        ew = float(fwd[elig[elig].index].dropna().mean())
        # Share of the portfolio replaced: each replaced name is one sale plus one purchase.
        changed = len(set(picks) - set(held)) / len(picks) if held else 1.0
        port -= (2 * changed * cost) if held else cost
        rows.append({"date": d1.strftime("%Y-%m-%d"), "ret": port, "ew": ew, "turnover": changed})
        held = picks
    return _stats(rows)


def _stats(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not rows:
        return {"months": 0}
    r = np.array([x["ret"] for x in rows])
    b = np.array([x["ew"] for x in rows])
    eq, eqb = np.cumprod(1 + r), np.cumprod(1 + b)
    years = len(r) / 12

    def cagr(e):
        return float(e[-1] ** (1 / years) - 1) if years > 0 and e[-1] > 0 else None

    def dd(e):
        return float((e / np.maximum.accumulate(e) - 1).min())

    return {
        "months": int(len(r)), "start": rows[0]["date"], "end": rows[-1]["date"],
        "cagr": cagr(eq), "ew_cagr": cagr(eqb),
        "excess_cagr": (cagr(eq) - cagr(eqb)) if cagr(eq) is not None and cagr(eqb) is not None else None,
        "total": float(eq[-1] - 1), "ew_total": float(eqb[-1] - 1),
        "vol": float(r.std(ddof=1) * np.sqrt(12)) if len(r) > 1 else None,
        "sharpe": float(r.mean() / r.std(ddof=1) * np.sqrt(12)) if len(r) > 1 and r.std(ddof=1) > 0 else None,
        "max_dd": dd(eq), "ew_max_dd": dd(eqb),
        "months_beat_ew": float(np.mean(r > b)),
        "avg_turnover": float(np.mean([x["turnover"] for x in rows])),
        "curve": [{"date": x["date"], "value": float(v), "ew": float(w)} for x, v, w in zip(rows, eq, eqb)],
    }


def _load_close(symbols: List[str], start: str, workers: int = 4,
                progress: Optional[Callable[[int, int], None]] = None, period: Optional[str] = None) -> pd.DataFrame:
    from .data import market_data
    series, done = {}, 0

    def one(sym: str):
        df, _ = market_data.get_history(sym, start=start) if not period else market_data.get_history(sym, period=period)
        return sym, df["Close"]

    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futs = [ex.submit(one, s) for s in symbols]
        for f in as_completed(futs):
            done += 1
            try:
                sym, s = f.result()
                series[sym] = s[~s.index.duplicated(keep="last")]
            except Exception:
                pass
            if progress:
                progress(done, len(symbols))
    if not series:
        raise RuntimeError("no price history could be loaded")
    return pd.DataFrame(series).sort_index().ffill(limit=5)


def run_backtest(list_key: str = "nifty200", top_n: int = config.RANK_TOP_N, workers: int = 4) -> Dict[str, Any]:
    t0 = time.time()
    syms = [m["symbol"] for m in universe.index_members(list_key)]
    print(f"[{datetime.now():%H:%M:%S}] loading {len(syms)} stocks from {DATA_START}", flush=True)
    close = _load_close(syms, DATA_START, workers)
    from .data import market_data
    bench_close = market_data.get_history("^NSEI", start=DATA_START)[0]["Close"]
    fac = factors(close)
    cands = []
    for v in VARIANTS:
        for tf in (True, False):
            fit = backtest(close, fac, v, tf, top_n, *FIT)
            val = backtest(close, fac, v, tf, top_n, *VALIDATE)
            oos = backtest(close, fac, v, tf, top_n, OOS_START, None)
            cands.append({"variant": v, "trend_filter": tf, "fit": fit, "validate": val, "oos": oos})
            print(f"  {v:14s} trend={tf!s:5s} fit excess {fit.get('excess_cagr', 0):+.3f}  "
                  f"validate {val.get('excess_cagr', 0):+.3f}  oos {oos.get('excess_cagr', 0):+.3f}", flush=True)
    best = max(cands, key=lambda c: c["fit"].get("excess_cagr") or -9)
    adopted = (best["validate"].get("excess_cagr") or -1) > 0
    chosen = best if adopted else next(c for c in cands if c["variant"] == DEFAULT["variant"]
                                       and c["trend_filter"] == DEFAULT["trend_filter"])
    validated = (chosen["validate"].get("excess_cagr") or -1) > 0
    idx_oos = bench_close[bench_close.index >= pd.Timestamp(OOS_START)]
    nifty_oos = float(idx_oos.iloc[-1] / idx_oos.iloc[0] - 1) if len(idx_oos) > 1 else None
    out = {
        "list": list_key, "top_n": top_n, "stocks": int(close.shape[1]),
        "chosen": {"variant": chosen["variant"], "trend_filter": chosen["trend_filter"],
                   "description": VARIANTS[chosen["variant"]]},
        "selection": {"candidate": {"variant": best["variant"], "trend_filter": best["trend_filter"]},
                      "adopted": adopted, "validated": validated, "fit": list(FIT), "validate": list(VALIDATE)},
        "chosen_result": {k: chosen[k] for k in ("fit", "validate", "oos")},
        "candidates": [{"variant": c["variant"], "trend_filter": c["trend_filter"],
                        **{p: {k: c[p].get(k) for k in ("cagr", "ew_cagr", "excess_cagr", "sharpe", "max_dd",
                                                       "months_beat_ew", "avg_turnover", "months")}
                           for p in ("fit", "validate", "oos")}} for c in cands],
        "nifty50_oos_total": nifty_oos,
        "oos_start": OOS_START, "cost_per_side": config.COST_PER_SIDE,
        "survivorship_note": "Stocks are today's index members, so past losers that left the index are missing.",
        "created": datetime.now().isoformat(timespec="seconds"), "seconds": round(time.time() - t0),
    }
    tmp = RECORD_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, indent=1), encoding="utf-8")
    tmp.replace(RECORD_FILE)
    print(f"[{datetime.now():%H:%M:%S}] chosen {chosen['variant']} trend={chosen['trend_filter']} "
          f"(candidate {best['variant']}, adopted={adopted}); wrote {RECORD_FILE}", flush=True)
    return out


def record() -> Optional[Dict[str, Any]]:
    try:
        return json.loads(RECORD_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def chosen() -> Dict[str, Any]:
    rec = record()
    return (rec or {}).get("chosen") or {**DEFAULT, "description": VARIANTS[DEFAULT["variant"]]}


# --------------------------------------------------------------------------- live ranking
def compute(list_key: str = config.RANK_LIST, top_n: int = config.RANK_TOP_N,
            progress: Optional[Callable[[int, int], None]] = None) -> Dict[str, Any]:
    members = universe.symbols_for(list_key)
    names = {m["symbol"]: m for m in members}
    close = _load_close(list(names), DATA_START, config.SCAN_WORKERS, progress, period="2y")
    fac = factors(close)
    ch = chosen()
    day = close.index[-1]
    me = month_ends(close.index, close.index[0].strftime("%Y-%m-%d"), None)
    prev_me = [d for d in me if d < day.replace(day=1)]
    last_month = pick(fac, prev_me[-1], ch["variant"], ch["trend_filter"], top_n) if prev_me else []
    measure = fac[ch["variant"]].loc[day]
    ok = measure.notna() & (fac["_bars"].loc[day] >= MIN_BARS)
    if ch["trend_filter"]:
        ok &= fac["_above_200d"].loc[day].fillna(False).astype(bool)
    order = measure[ok].sort_values(ascending=False)
    pct = measure[measure.notna()].rank(pct=True)
    rows = []
    for rank, sym in enumerate(order.index, 1):
        m = names.get(sym, {})
        rows.append({"rank": rank, "symbol": sym, "name": m.get("name", sym), "industry": m.get("industry"),
                     "price": float(close[sym].iloc[-1]), "measure": float(order[sym]),
                     "percentile": float(pct.get(sym, np.nan)),
                     **{v: _flt(fac[v].loc[day].get(sym)) for v in VARIANTS},
                     "vol": _flt(fac["_vol"].loc[day].get(sym)),
                     "top": rank <= top_n, "new": rank <= top_n and sym not in last_month})
    excluded = int((measure.notna() & ~ok).sum())
    out = {"list": list_key, "as_of": day.strftime("%Y-%m-%d"), "top_n": top_n, "method": ch,
           "rows": rows, "dropped_from_top": [s for s in last_month if s not in order.index[:top_n]],
           "last_month_end": prev_me[-1].strftime("%Y-%m-%d") if prev_me else None,
           "excluded_by_trend": excluded if ch["trend_filter"] else 0, "stocks": int(close.shape[1]),
           "finished": datetime.now().isoformat(timespec="seconds")}
    userdata.write_json(f"ranking_{list_key}.json", out)
    return out


def _flt(v: Any) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return None if np.isnan(x) else x


def latest(list_key: str = config.RANK_LIST) -> Optional[Dict[str, Any]]:
    return userdata.read_json(f"ranking_{list_key}.json", None)


def start(list_key: str = config.RANK_LIST) -> str:
    universe.symbols_for(list_key)   # raises KeyError for an unknown list
    with _lock:
        for jid, j in _jobs.items():
            if j["status"] == "running" and j["list"] == list_key:
                return jid
        jid = uuid.uuid4().hex[:10]
        _jobs[jid] = {"id": jid, "list": list_key, "status": "running", "done": 0, "total": 0, "result": None}

    def prog(done: int, total: int) -> None:
        _jobs[jid].update(done=done, total=total)

    def work() -> None:
        try:
            _jobs[jid]["result"] = compute(list_key, progress=prog)
            _jobs[jid]["status"] = "done"
        except Exception as e:
            _jobs[jid].update(status="error", error=f"{type(e).__name__}: {e}")

    threading.Thread(target=work, daemon=True).start()
    return jid


def get(job_id: str) -> Optional[Dict[str, Any]]:
    return _jobs.get(job_id)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Momentum ranking: backtest or rank today's list")
    ap.add_argument("--backtest", action="store_true", help="test the measures and write analysis/ranking.json")
    ap.add_argument("--list", default=config.RANK_LIST)
    ap.add_argument("--top", type=int, default=config.RANK_TOP_N)
    a = ap.parse_args(argv)
    if a.backtest:
        run_backtest(a.list, a.top)
    else:
        res = compute(a.list, a.top)
        for r in res["rows"][:a.top]:
            print(f"{r['rank']:3d} {r['symbol']:16s} {r['measure']:+.3f}{'  new' if r['new'] else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
