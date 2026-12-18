"""Paper trading: two simulated accounts that follow the app's advice with pretend
money, so you can see real profit and loss before risking your own.

  signals   Buys every STRONG BUY (PAPER_MIN_ACTION) on the 30-day horizon from the
            daily scan of PAPER_SIGNAL_LIST, with the tested exit rules: entry at
            the next open, stop = stop_mult x ATR, target, 3-ATR trailing stop, time
            exit. Each trade risks PAPER_RISK_PCT of equity; at most
            PAPER_MAX_POSITIONS open. Exits use the same code as the backtest
            (analysis/plan_sim.walk).
  momentum  Holds the top RANK_TOP_N of the momentum ranking in equal weights and
            rebalances once a month at the next open.

Both pay COST_PER_SIDE on every buy and sell and start with PAPER_CAPITAL. The daily
job updates them after the scan; state lives in userdata/paper.json.
"""
import math
from datetime import date
from typing import Any, Callable, Dict, List, Optional

import numpy as np
import pandas as pd

from . import config, userdata
from .analysis import indicators, plan_sim

FILE = "paper.json"
ORDER = {"STRONG BUY": 2, "BUY": 1}
BENCH = "^NSEI"

Loader = Callable[[str], pd.DataFrame]


def _default_loader(symbol: str) -> pd.DataFrame:
    from .data import market_data
    return market_data.get_history(symbol)[0]


def _new_account(kind: str) -> Dict[str, Any]:
    name = (f"Signals: {config.PAPER_MIN_ACTION} on the 30-day horizon" if kind == "signals"
            else f"Momentum: top {config.RANK_TOP_N} of {config.RANK_LIST}, monthly")
    return {"kind": kind, "name": name, "start_capital": config.PAPER_CAPITAL, "cash": config.PAPER_CAPITAL,
            "started": date.today().isoformat(), "positions": [], "closed": [], "equity": [],
            "bench_start": None, "last_rebalance": None, "pending_rebalance": None}


def read_state() -> Dict[str, Any]:
    st = userdata.read_json(FILE, None) or {}
    accts = st.setdefault("accounts", {})
    for k in ("signals", "momentum"):
        accts.setdefault(k, _new_account(k))
    return st


def save(st: Dict[str, Any]) -> None:
    userdata.write_json(FILE, st)


def reset(kind: Optional[str] = None) -> Dict[str, Any]:
    with userdata.locked():
        st = read_state()
        for k in ([kind] if kind else ["signals", "momentum"]):
            st["accounts"][k] = _new_account(k)
        save(st)
    return st


def _first_after(idx: pd.DatetimeIndex, day: str) -> Optional[int]:
    i = int(np.searchsorted(idx.values, np.datetime64(pd.Timestamp(day)), side="right"))
    return i if i < len(idx) else None


def _arrays(df: pd.DataFrame):
    atr = indicators.atr(df["High"], df["Low"], df["Close"], 14)
    return ([float(x) for x in df[k].to_numpy()] for k in ("Open", "High", "Low", "Close")), \
        [float(x) for x in atr.to_numpy()]


def equity_of(acct: Dict[str, Any]) -> float:
    return acct["cash"] + sum(p["qty"] * (p.get("last") or p.get("entry") or 0) for p in acct["positions"]
                              if p.get("status", "open") == "open")


def _snapshot(acct: Dict[str, Any], day: Optional[str]) -> None:
    if not day:
        return
    eq = equity_of(acct)
    pts = [p for p in acct["equity"] if p["date"] != day]
    pts.append({"date": day, "equity": round(eq, 2), "cash": round(acct["cash"], 2)})
    acct["equity"] = sorted(pts, key=lambda p: p["date"])[-800:]


def _close_position(acct: Dict[str, Any], p: Dict[str, Any], px: float, day: str, reason: str) -> None:
    cost = config.COST_PER_SIDE
    acct["cash"] += p["qty"] * px * (1 - cost)
    pnl = p["qty"] * (px * (1 - cost) - p["entry"] * (1 + cost))
    risk = p.get("risk")
    acct["closed"].append({**{k: p.get(k) for k in ("symbol", "name", "qty", "entry", "entry_date", "stop0",
                                                    "target", "signal_date", "score")},
                           "exit": px, "exit_date": day, "reason": reason, "pnl": pnl,
                           "ret": px / p["entry"] - 1 - 2 * cost,
                           "r": (pnl / (p["qty"] * risk)) if risk else None})
    acct["positions"].remove(p)


# --------------------------------------------------------------------------- signals account
def update_signals(acct: Dict[str, Any], rows: List[Dict[str, Any]], load: Loader) -> Dict[str, Any]:
    """Fill pending entries, walk open trades to their exits, then queue new signals."""
    cost = config.COST_PER_SIDE
    events = {"filled": 0, "closed": 0, "queued": 0, "skipped": 0}
    latest_day = None
    for p in list(acct["positions"]):
        try:
            df = load(p["symbol"])
        except Exception:
            continue
        idx = df.index
        (o, h, lo, c), atr = _arrays(df)
        latest_day = max(latest_day or "", idx[-1].strftime("%Y-%m-%d"))
        if p["status"] == "pending":
            e = _first_after(idx, p["signal_date"])
            if e is None:
                continue
            entry = o[e]
            risk = p["stop_mult"] * p["atr"]
            if not (entry > 0 and risk > 0):
                acct["positions"].remove(p)
                events["skipped"] += 1
                continue
            budget = equity_of(acct) * config.PAPER_RISK_PCT / 100
            qty = math.floor(min(budget / risk, acct["cash"] / (entry * (1 + cost))))
            if qty < 1:
                acct["positions"].remove(p)
                events["skipped"] += 1
                continue
            acct["cash"] -= qty * entry * (1 + cost)
            p.update(status="open", qty=qty, entry=entry, entry_date=idx[e].strftime("%Y-%m-%d"), risk=risk,
                     stop0=entry - risk, target=(entry + p["target_r"] * risk) if p.get("target_r") else None)
            events["filled"] += 1
        e = int(np.searchsorted(idx.values, np.datetime64(pd.Timestamp(p["entry_date"]))))
        if e >= len(idx):
            continue
        xi, px, reason, stop_now = plan_sim.walk(o, h, lo, c, atr, e, p["entry"], p["stop0"], p.get("target"),
                                                 int(p["max_hold"]), float(p.get("trail_mult") or plan_sim.TRAIL_MULT))
        if reason == "open":
            p.update(last=c[-1], last_date=idx[-1].strftime("%Y-%m-%d"), stop=stop_now)
        else:
            _close_position(acct, p, px, idx[xi].strftime("%Y-%m-%d"), reason)
            events["closed"] += 1

    held = {p["symbol"] for p in acct["positions"]}
    need = ORDER.get(config.PAPER_MIN_ACTION.upper(), 2)
    cands = sorted((r for r in rows if ORDER.get(r.get("action"), 0) >= need and r["symbol"] not in held
                    and r.get("atr")), key=lambda r: -(r.get("score") or 0))
    for r in cands:
        if len(acct["positions"]) >= config.PAPER_MAX_POSITIONS:
            break
        rules = r.get("rules") or {}
        acct["positions"].append({
            "symbol": r["symbol"], "name": r.get("name"), "status": "pending", "signal_date": r["as_of"],
            "score": r.get("score"), "atr": float(r["atr"]), "stop_mult": float(rules.get("stop_mult") or 3.0),
            "target_r": rules.get("target_r"), "max_hold": int(rules.get("max_hold") or 60),
            "trail_mult": float(rules.get("trail_mult") or plan_sim.TRAIL_MULT)})
        held.add(r["symbol"])
        events["queued"] += 1
        latest_day = max(latest_day or "", r["as_of"])
    _snapshot(acct, latest_day)
    return events


# --------------------------------------------------------------------------- momentum account
def update_momentum(acct: Dict[str, Any], ranking: Optional[Dict[str, Any]], load: Loader) -> Dict[str, Any]:
    """Monthly: decide on the latest ranking, fill at the next open. Daily: mark to market."""
    cost = config.COST_PER_SIDE
    events = {"bought": 0, "sold": 0, "rebalanced": False}
    latest_day = None
    pend = acct.get("pending_rebalance")
    if pend:
        frames = {}
        for s in set(pend["target"]) | {p["symbol"] for p in acct["positions"]}:
            try:
                frames[s] = load(s)
            except Exception:
                frames[s] = None
        fill_idx = {s: (_first_after(df.index, pend["decided"]) if df is not None else None) for s, df in frames.items()}
        if all(fill_idx.get(s) is not None for s in pend["target"] if frames.get(s) is not None):
            for p in list(acct["positions"]):
                if p["symbol"] not in pend["target"]:
                    df, i = frames.get(p["symbol"]), fill_idx.get(p["symbol"])
                    if df is not None and i is not None:
                        _close_position(acct, p, float(df["Open"].iloc[i]), df.index[i].strftime("%Y-%m-%d"),
                                        "rebalance")
                        events["sold"] += 1
            have = {p["symbol"] for p in acct["positions"]}
            new = [s for s in pend["target"] if s not in have and frames.get(s) is not None]
            per = equity_of(acct) / max(1, len(pend["target"]))
            for s in new:
                df, i = frames[s], fill_idx[s]
                px = float(df["Open"].iloc[i])
                qty = math.floor(min(per, acct["cash"]) / (px * (1 + cost)))
                if qty < 1:
                    continue
                acct["cash"] -= qty * px * (1 + cost)
                acct["positions"].append({"symbol": s, "name": pend.get("names", {}).get(s), "status": "open",
                                          "qty": qty, "entry": px, "entry_date": df.index[i].strftime("%Y-%m-%d"),
                                          "risk": None, "last": px})
                events["bought"] += 1
            acct["last_rebalance"] = pend["decided"][:7]
            acct["pending_rebalance"] = None
            events["rebalanced"] = True
    for p in acct["positions"]:
        try:
            df = load(p["symbol"])
        except Exception:
            continue
        p["last"] = float(df["Close"].iloc[-1])
        p["last_date"] = df.index[-1].strftime("%Y-%m-%d")
        latest_day = max(latest_day or "", p["last_date"])
    if ranking and ranking.get("rows") and not acct.get("pending_rebalance"):
        month = ranking["as_of"][:7]
        if acct.get("last_rebalance") != month:
            top = [r for r in ranking["rows"] if r.get("top")]
            acct["pending_rebalance"] = {"decided": ranking["as_of"], "target": [r["symbol"] for r in top],
                                         "names": {r["symbol"]: r.get("name") for r in top}}
        latest_day = max(latest_day or "", ranking["as_of"])
    _snapshot(acct, latest_day)
    return events


# --------------------------------------------------------------------------- daily entry point
def update(scan_rows: List[Dict[str, Any]], ranking: Optional[Dict[str, Any]],
           loader: Optional[Loader] = None) -> Dict[str, Any]:
    loader = loader or _default_loader
    with userdata.locked():
        st = read_state()
        for acct in st["accounts"].values():
            if acct.get("bench_start") is None:
                try:
                    b = loader(BENCH)
                    acct["bench_start"] = {"date": b.index[-1].strftime("%Y-%m-%d"),
                                           "close": float(b["Close"].iloc[-1])}
                except Exception:
                    pass
        out = {"signals": update_signals(st["accounts"]["signals"], scan_rows, loader),
               "momentum": update_momentum(st["accounts"]["momentum"], ranking, loader)}
        try:   # Nifty close on each equity date, for the comparison chart
            b = loader(BENCH)["Close"]
            by_day = {d.strftime("%Y-%m-%d"): float(v) for d, v in b.items()}
            for acct in st["accounts"].values():
                for pt in acct["equity"]:
                    if pt.get("bench") is None and pt["date"] in by_day:
                        pt["bench"] = by_day[pt["date"]]
        except Exception:
            pass
        save(st)
    return out


def summary(bench_loader: Optional[Loader] = None) -> Dict[str, Any]:
    st = read_state()
    bench_now = None
    try:
        b = (bench_loader or _default_loader)(BENCH)
        bench_now = float(b["Close"].iloc[-1])
    except Exception:
        pass
    out = {}
    for k, a in st["accounts"].items():
        eq = equity_of(a)
        closed = a["closed"]
        wins = [x for x in closed if (x.get("pnl") or 0) > 0]
        bs = a.get("bench_start") or {}
        out[k] = {**{x: a.get(x) for x in ("kind", "name", "start_capital", "cash", "started", "last_rebalance",
                                          "pending_rebalance")},
                  "equity_now": eq, "return": eq / a["start_capital"] - 1,
                  "bench_return": (bench_now / bs["close"] - 1) if bench_now and bs.get("close") else None,
                  "bench_since": bs.get("date"),
                  "open": [p for p in a["positions"]], "closed": closed[::-1][:100],
                  "closed_count": len(closed), "win_rate": len(wins) / len(closed) if closed else None,
                  "realized_pnl": sum(x.get("pnl") or 0 for x in closed),
                  "avg_r": (float(np.mean([x["r"] for x in closed if x.get("r") is not None]))
                            if any(x.get("r") is not None for x in closed) else None),
                  "equity": a["equity"]}
    return {"accounts": out, "settings": {"capital": config.PAPER_CAPITAL, "risk_pct": config.PAPER_RISK_PCT,
                                          "max_positions": config.PAPER_MAX_POSITIONS,
                                          "signal_list": config.PAPER_SIGNAL_LIST,
                                          "min_action": config.PAPER_MIN_ACTION, "cost_per_side": config.COST_PER_SIDE}}
