"""Prediction journal: every verdict you look at (and every scan) is recorded, then
scored once its horizon has passed, so you can see how the tool does on the
stocks you actually follow, not only on the calibration basket.

Storage: userdata/journal.jsonl, append-only; the last row per
symbol|horizon|as_of wins. score_pending() compacts the file.

Scoring, once `h` trading days have passed since `as_of`:
  * fwd_return: close h days later / close at as_of - 1
  * hit: BUY/STRONG BUY right if fwd > 0, SELL/STRONG SELL right if fwd < 0 (HOLD not scored)
  * plan_r (BUY verdicts): the displayed long plan replayed: entry at the next open,
    exit at the plan's stop-loss or first target, or at the close after max_hold days.
"""
from datetime import date
from typing import Any, Callable, Dict, List, Optional

import numpy as np
import pandas as pd

from . import config, userdata

FILE = "journal.jsonl"


def _key(e: Dict[str, Any]) -> str:
    return f"{e['symbol']}|{e['horizon']}|{e['as_of']}"


def entry_from(result: Dict[str, Any], source: str) -> Dict[str, Any]:
    v, p = result["verdict"], result["plan"]
    lp = p["long"]
    return {
        "symbol": result["symbol"], "name": result.get("name"), "horizon": result["horizon"]["key"],
        "h": result["horizon"]["days"], "as_of": result["as_of"], "recorded": date.today().isoformat(),
        "source": source, "action": v["action"], "score": v["score"], "confidence": v["confidence"],
        "price": result["price"]["last"], "currency": result.get("currency"),
        "entry": lp["entry"], "stop": lp["stop_loss"],
        "target": lp["targets"][0]["price"] if lp.get("targets") else None,
        "max_hold": (p.get("rules") or {}).get("max_hold") or 2 * result["horizon"]["days"],
        "regime": (result.get("regime") or {}).get("key"),
        "fund_quality": (result.get("fundamentals") or {}).get("quality"),
        "insider": (result.get("insider") or {}).get("label"),
        "status": "pending",
    }


def record(result: Dict[str, Any], source: str) -> None:
    record_many([result], source)


def record_many(results: List[Dict[str, Any]], source: str) -> None:
    rows = []
    for r in results:
        try:
            rows.append(entry_from(r, source))
        except (KeyError, TypeError, IndexError):
            continue
    userdata.append_jsonl(FILE, rows)


def _all() -> List[Dict[str, Any]]:
    """Latest row per key, oldest first. A scored row is never replaced by a later pending duplicate."""
    out: Dict[str, Dict[str, Any]] = {}
    for e in userdata.read_jsonl(FILE):
        k = _key(e)
        old = out.get(k)
        if old and old.get("status") == "scored" and e.get("status") != "scored":
            continue
        if old and e.get("status") != "scored":
            e["source"] = old["source"] if old["source"] == e["source"] else "analyze+scan"
        out[k] = e
    return sorted(out.values(), key=lambda e: (e["as_of"], e["symbol"]))


def entries(limit: int = 300, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
    rows = _all()
    if symbol:
        rows = [e for e in rows if e["symbol"] == symbol.upper()]
    return rows[::-1][:limit]


def replay_levels(df: pd.DataFrame, i: int, stop: float, target: Optional[float], max_hold: int,
                  cost: float) -> Optional[Dict[str, Any]]:
    """Entry at the open after bar i; exit at stop (gaps at the open), target, or time."""
    n = len(df)
    e = i + 1
    if e >= n:
        return None
    o, h, lo, c = (df[k].to_numpy(dtype=float) for k in ("Open", "High", "Low", "Close"))
    entry = o[e]
    risk = entry - stop
    if not risk > 0:
        return None
    last = min(e + max_hold, n) - 1
    exit_px, reason = c[last], "time"
    for j in range(e, last + 1):
        if j > e and o[j] <= stop:
            exit_px, reason = o[j], "stop"
            break
        if lo[j] <= stop:
            exit_px, reason = stop, "stop"
            break
        if target and h[j] >= target:
            exit_px, reason = (o[j] if j > e and o[j] >= target else target), "target"
            break
    else:
        if last == n - 1 and last - e + 1 < max_hold:
            return {"reason": "open", "r": (c[last] - entry) / risk}
    return {"reason": reason, "r": (exit_px - entry) / risk - cost * (entry + exit_px) / risk,
            "ret": exit_px / entry - 1 - 2 * cost}


def score_pending(loader: Optional[Callable[[str], pd.DataFrame]] = None) -> Dict[str, Any]:
    """Score every pending entry whose horizon has passed; compacts the journal file."""
    from .data import market_data
    load = loader or (lambda s: market_data.get_history(s)[0])
    with userdata.locked():
        rows = _all()
        pending_syms = sorted({e["symbol"] for e in rows if e.get("status") != "scored"})
        frames: Dict[str, Optional[pd.DataFrame]] = {}
        for s in pending_syms:
            try:
                frames[s] = load(s)
            except Exception:
                frames[s] = None
        scored = 0
        for e in rows:
            if e.get("status") == "scored":
                continue
            df = frames.get(e["symbol"])
            if df is None or df.empty:
                continue
            idx = df.index
            i = int(np.searchsorted(idx.values, np.datetime64(pd.Timestamp(e["as_of"])), side="right")) - 1
            if i < 0 or i + e["h"] >= len(idx):
                continue
            close = df["Close"]
            fwd = float(close.iloc[i + e["h"]] / close.iloc[i] - 1)
            act = e["action"]
            e["fwd_return"] = fwd
            e["hit"] = (fwd > 0) if "BUY" in act else ((fwd < 0) if "SELL" in act else None)
            if "BUY" in act and e.get("stop"):
                rp = replay_levels(df, i, e["stop"], e.get("target"), int(e.get("max_hold") or 2 * e["h"]),
                                   config.COST_PER_SIDE)
                if rp and rp["reason"] != "open":
                    e["plan_r"], e["plan_exit"] = rp["r"], rp["reason"]
            e["status"] = "scored"
            e["scored_on"] = date.today().isoformat()
            scored += 1
        userdata.write_jsonl(FILE, rows)
    return {"scored": scored, "pending": sum(1 for e in rows if e.get("status") != "scored"), "total": len(rows)}


def stats() -> Dict[str, Any]:
    rows = [e for e in _all() if e.get("status") == "scored"]
    by_action = []
    for act in ("STRONG BUY", "BUY", "HOLD", "SELL", "STRONG SELL"):
        sub = [e for e in rows if e["action"] == act]
        hits = [e["hit"] for e in sub if e.get("hit") is not None]
        rs = [e["plan_r"] for e in sub if e.get("plan_r") is not None]
        by_action.append({
            "action": act, "n": len(sub),
            "hit_rate": float(np.mean(hits)) if hits else None,
            "avg_return": float(np.mean([e["fwd_return"] for e in sub])) if sub else None,
            "plan_trades": len(rs), "plan_avg_r": float(np.mean(rs)) if rs else None,
            "plan_win_rate": float(np.mean([r > 0 for r in rs])) if rs else None,
        })
    all_rows = _all()
    return {"scored": len(rows), "pending": sum(1 for e in all_rows if e.get("status") != "scored"),
            "base_up_rate": float(np.mean([e["fwd_return"] > 0 for e in rows])) if rows else None,
            "by_action": by_action,
            "buys_by_fundamentals": _split(rows, "fund_quality", ("strong", "ok", "weak")),
            "buys_by_insider": _split(rows, "insider", ("buying", "mixed", "selling"))}


def _split(rows: List[Dict[str, Any]], field: str, values) -> List[Dict[str, Any]]:
    """BUY / STRONG BUY verdicts grouped by a tag, to measure the unbacktested checks on your own record."""
    buys = [e for e in rows if "BUY" in e["action"] and e.get("hit") is not None]
    out = []
    for v in values:
        sub = [e for e in buys if e.get(field) == v]
        out.append({"value": v, "n": len(sub),
                    "hit_rate": float(np.mean([e["hit"] for e in sub])) if sub else None,
                    "avg_return": float(np.mean([e["fwd_return"] for e in sub])) if sub else None})
    return out
