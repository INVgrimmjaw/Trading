"""Measure whether news scores actually predict prices, and weight news by it.

Every analysis logs the stock's news score (userdata/news_log.jsonl, one row
per symbol per day). The daily job checks rows old enough to know the outcome
DAILY_HORIZON trading days later and writes userdata/news_stats.json:

  edge = hit rate of the news direction  -  base rate of that direction

The news weight in the verdict is multiplied by clip(edge / 0.05, 0, 2) once at
least MIN_SAMPLES non-neutral scores have been checked (until then, 1): news that
proves useless fades out, news that proves useful can count up to double.
"""
from datetime import date
from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

from .. import config, userdata

LOG = "news_log.jsonl"
STATS = "news_stats.json"
MIN_SAMPLES = 100
NEUTRAL = 0.15


def record(symbol: str, as_of: str, price: float, sentiment: Dict[str, Any]) -> None:
    if not sentiment or not sentiment.get("available"):
        return
    row = {"date": as_of, "symbol": symbol, "score": sentiment.get("score"),
           "confidence": sentiment.get("confidence"), "provider": sentiment.get("provider"), "price": price,
           "logged": date.today().isoformat()}
    with userdata.locked():
        rows = userdata.read_jsonl(LOG)
        if any(r["symbol"] == symbol and r["date"] == as_of for r in rows[-500:]):
            return
        userdata.append_jsonl(LOG, [row])


def stats() -> Dict[str, Any]:
    return userdata.read_json(STATS, {})


def multiplier() -> float:
    s = stats()
    if (s.get("n") or 0) < MIN_SAMPLES or s.get("edge") is None:
        return 1.0
    return float(np.clip(s["edge"] / 0.05, 0.0, 2.0))


def evaluate(history_loader=None) -> Dict[str, Any]:
    """Score logged rows whose outcome is known. `history_loader(symbol) -> DataFrame` for tests."""
    from ..data import market_data
    load = history_loader or (lambda s: market_data.get_history(s)[0])
    h = config.HORIZONS[config.DAILY_HORIZON]["days"]
    rows = [r for r in userdata.read_jsonl(LOG) if r.get("score") is not None and abs(r["score"]) >= NEUTRAL]
    out = []
    for sym in sorted({r["symbol"] for r in rows}):
        try:
            close = load(sym)["Close"]
        except Exception:
            continue
        idx = close.index
        for r in (x for x in rows if x["symbol"] == sym):
            i = int(np.searchsorted(idx.values, np.datetime64(pd.Timestamp(r["date"])), side="right")) - 1
            if i < 0 or i + h >= len(idx):
                continue
            fwd = float(close.iloc[i + h] / close.iloc[i] - 1)
            out.append({"bull": r["score"] > 0, "up": fwd > 0, "fwd": fwd})
    if not out:
        res = {"n": 0, "edge": None, "horizon_days": h, "updated": date.today().isoformat()}
    else:
        d = pd.DataFrame(out)
        base_up = float(d["up"].mean())
        hit = np.where(d["bull"], d["up"], ~d["up"]).mean()
        expected = np.where(d["bull"], base_up, 1 - base_up).mean()
        res = {"n": int(len(d)), "hit_rate": float(hit), "expected": float(expected),
               "edge": float(hit - expected), "bullish": int(d["bull"].sum()), "bearish": int((~d["bull"]).sum()),
               "horizon_days": h, "updated": date.today().isoformat()}
    res["multiplier"] = None
    userdata.write_json(STATS, res)
    res["multiplier"] = multiplier()
    userdata.write_json(STATS, res)
    return res


def status() -> Optional[Dict[str, Any]]:
    s = stats()
    logged = len(userdata.read_jsonl(LOG))
    return {**s, "logged": logged, "multiplier": multiplier(), "min_samples": MIN_SAMPLES}
