"""Replay the trade plan (entry, stop, target, trailing stop) on history.

Rules, long side only:
  * A BUY reading (score >= buy threshold) at a close opens a trade at the NEXT
    day's open. Only one trade at a time; a new one can open after an exit.
  * Initial stop = entry - stop_mult x ATR (ATR of the signal day). 1R is that distance.
  * Target = entry + target_r x R, or none (exit by trailing stop or time only).
  * Trailing stop: highest high since entry minus 3 x ATR, applied from the next
    day, and the stop only ever rises.
  * Each day the stop is checked before the target (the conservative order when
    both fall inside one daily bar). A gap through the stop exits at the open.
  * Time exit at the close after max_hold bars.
  * Costs: COST_PER_SIDE on entry and exit, also expressed in R.

R per trade is the unit that matters with risk-based position sizing (each
trade risks the same share of capital), so parameters are compared on R per year.
"""
from typing import Any, Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd

STOP_GRID = (1.0, 1.5, 2.0, 2.5, 3.0)
TARGET_GRID = (1.5, 2.0, 3.0, None)
TRAIL_MULT = 3.0


def walk(o: List[float], h: List[float], lo: List[float], c: List[float], atr: List[float], e: int,
         entry: float, stop0: float, target: Optional[float], max_hold: int,
         trail_mult: float = TRAIL_MULT) -> Tuple[int, float, str, float]:
    """Follow one long trade entered at the open of bar `e`. Returns (exit index, exit price,
    reason, current stop). Reason is stop / trail / target / time, or "open" when the data
    ends before an exit. Shared by the backtest and the paper-trading account."""
    n = len(c)
    stop = stop0
    hh = entry
    last = min(e + max_hold, n) - 1
    for i in range(e, last + 1):
        if i > e and o[i] <= stop:
            return i, o[i], ("stop" if stop <= stop0 else "trail"), stop
        if lo[i] <= stop:
            return i, stop, ("stop" if stop <= stop0 else "trail"), stop
        if target is not None:
            if i > e and o[i] >= target:
                return i, o[i], "target", stop
            if h[i] >= target:
                return i, target, "target", stop
        hh = max(hh, h[i])
        if atr[i] == atr[i]:
            stop = max(stop, hh - trail_mult * atr[i])
    if last == n - 1 and last - e + 1 < max_hold:
        return last, c[last], "open", stop
    return last, c[last], "time", stop


def simulate(ind: pd.DataFrame, points: pd.Series, buy_thr: float, stop_mult: float,
             target_r: Optional[float], max_hold: int, cost: float, start: int = 0,
             end: Optional[int] = None, trail_mult: float = TRAIL_MULT) -> List[Dict[str, Any]]:
    """Trades whose signal day falls in [start, end). Open trades at the data end are marked open."""
    o = ind["Open"].to_numpy(dtype=float).tolist()
    h = ind["High"].to_numpy(dtype=float).tolist()
    lo = ind["Low"].to_numpy(dtype=float).tolist()
    c = ind["Close"].to_numpy(dtype=float).tolist()
    atr = ind["atr"].to_numpy(dtype=float).tolist()
    sig = np.nan_to_num(points.to_numpy(dtype=float), nan=-1e9) >= buy_thr
    n = len(c)
    end = n - 1 if end is None else min(end, n - 1)
    trades: List[Dict[str, Any]] = []
    t = start
    while t < end:
        if not sig[t]:
            t += 1
            continue
        e = t + 1
        entry, a = o[e], atr[t]
        risk = stop_mult * a
        if not (entry > 0 and risk > 0) or entry != entry or risk != risk:
            t += 1
            continue
        stop0 = entry - risk
        target = entry + target_r * risk if target_r else None
        exit_i, exit_px, reason, _ = walk(o, h, lo, c, atr, e, entry, stop0, target, max_hold, trail_mult)
        cost_r = cost * (entry + exit_px) / risk
        trades.append({"signal_idx": t, "entry_idx": e, "exit_idx": exit_i, "entry": entry, "exit": exit_px,
                       "stop": stop0, "target": target, "risk": risk, "reason": reason,
                       "r": (exit_px - entry) / risk - cost_r,
                       "ret": exit_px / entry - 1 - 2 * cost, "bars": exit_i - e + 1})
        t = exit_i if exit_i > t else t + 1
    return trades


def stats(trades: Iterable[Dict[str, Any]], years: float) -> Dict[str, Any]:
    closed = [x for x in trades if x["reason"] != "open"]
    if not closed:
        return {"trades": 0, "years": round(years, 2)}
    r = np.array([x["r"] for x in closed])
    ret = np.array([x["ret"] for x in closed])
    wins, losses = r[r > 0], r[r <= 0]
    reasons: Dict[str, int] = {}
    for x in closed:
        reasons[x["reason"]] = reasons.get(x["reason"], 0) + 1
    return {
        "trades": int(len(r)),
        "years": round(years, 2),
        "win_rate": float((r > 0).mean()),
        "avg_r": float(r.mean()),
        "total_r": float(r.sum()),
        "r_per_year": float(r.sum() / years) if years > 0 else None,
        "avg_return": float(ret.mean()),
        "avg_bars": float(np.mean([x["bars"] for x in closed])),
        "profit_factor": float(wins.sum() / -losses.sum()) if losses.sum() < 0 else None,
        "exits": reasons,
    }


def years_between(index: pd.DatetimeIndex, start: int, end: int) -> float:
    end = min(end, len(index) - 1)
    if end <= start:
        return 0.0
    return (index[end] - index[start]).days / 365.25


def describe(params: Dict[str, Any]) -> str:
    tgt = f"target {params['target_r']:g}R" if params.get("target_r") else "no fixed target"
    return f"stop {params['stop_mult']:g} x ATR, {tgt}, 3-ATR trailing stop, exit after {params['max_hold']} days"


def replay(ind: pd.DataFrame, points: pd.Series, params: Dict[str, Any], buy_thr: float, cost: float,
           start: int) -> Optional[Dict[str, Any]]:
    """This stock's plan replayed from `start` to today: stats plus the most recent trades."""
    trades = simulate(ind, points, buy_thr, params["stop_mult"], params.get("target_r"), params["max_hold"],
                      cost, start=start)
    years = years_between(ind.index, start, len(ind) - 1)
    if years < 0.25:
        return None
    idx = ind.index
    recent = [{"signal": idx[x["signal_idx"]].strftime("%Y-%m-%d"),
               "entry_date": idx[x["entry_idx"]].strftime("%Y-%m-%d"),
               "exit_date": idx[x["exit_idx"]].strftime("%Y-%m-%d"),
               "entry": x["entry"], "exit": x["exit"], "stop": x["stop"], "target": x["target"],
               "r": x["r"], "ret": x["ret"], "reason": x["reason"], "bars": x["bars"]} for x in trades[-8:]]
    return {"params": params, "rules": describe(params),
            "period": [idx[start].strftime("%Y-%m-%d"), idx[-1].strftime("%Y-%m-%d")],
            **stats(trades, years), "recent": recent[::-1]}
