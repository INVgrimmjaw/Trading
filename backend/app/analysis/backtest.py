"""Historical checks.

signal_reliability: for every signal and side, how often price moved in the
signalled direction over the horizon on THIS stock, compared with the stock's own
base rate (a bullish signal in a rising stock looks right most of the time by
default, so the useful number is the edge over that base rate). With a pooled
prior available, the prior's edge is what the score uses: on out-of-sample tests
the stock-specific estimate added noise, not accuracy. The stock's own numbers
are still reported.

validate_verdicts: replays the verdicts over a period the weights never saw.
"""
from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

from . import scoring
from .signals import META

NO_PRIOR_STRENGTH = 10.0  # without a prior, shrink own edge toward zero by 10 effective samples


def forward_returns(close: pd.Series, horizon: int) -> pd.Series:
    return close.shift(-horizon) / close - 1


def _side_stats(r: pd.Series, bullish: bool, base_up: float, n_eff_div: float,
                prior: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    n = int(len(r))
    hits = edge = avg = None
    if n:
        hits = float((r > 0).mean() if bullish else (r < 0).mean())
        expected = base_up if bullish else 1 - base_up
        edge = hits - expected
        avg = float(r.mean() * (1 if bullish else -1))
    if prior:
        used = float(prior["edge"])
    elif n:
        n_eff = n / n_eff_div
        used = edge * n_eff / (n_eff + NO_PRIOR_STRENGTH)
    else:
        used = 0.0
    return {
        "n": n, "hit_rate": hits, "edge": edge, "avg_return": avg,
        "prior_edge": float(prior["edge"]) if prior else None,
        "prior_hit_rate": prior.get("hit_rate") if prior else None,
        "prior_n": prior.get("n") if prior else None,
        "used_edge": float(used),
    }


def signal_reliability(raw: pd.DataFrame, fwd: pd.Series, horizon: int, start: int = 0,
                       end: Optional[int] = None, prior: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Stats over bars [start, end) whose forward return is known."""
    pos = np.arange(len(fwd))
    valid = fwd.notna().to_numpy() & (pos >= start)
    if end is not None:
        valid &= pos < end
    base_up = float((fwd[valid] > 0).mean()) if valid.any() else 0.5
    out: Dict[str, Any] = {"_base_up": base_up}
    for sid in raw.columns:
        s = raw[sid]
        state = META[sid]["kind"] == "state"
        thr = 0.25 if state else 0.0
        # State signals hold for many consecutive days whose forward windows
        # overlap, so they carry far fewer independent samples than days.
        div = float(horizon) if state else 1.0
        bull = valid & (s > thr).to_numpy()
        bear = valid & (s < -thr).to_numpy()
        p = (prior or {}).get(sid) or {}
        out[sid] = {
            "bull": _side_stats(fwd[bull], True, base_up, div, p.get("bull")),
            "bear": _side_stats(fwd[bear], False, base_up, div, p.get("bear")),
        }
    return out


def validate_verdicts(points: pd.Series, close: pd.Series, horizon: int, start: int, buy_thr: float,
                      cost: float) -> Optional[Dict[str, Any]]:
    """Verdict hit rates and a follow-the-verdicts simulation on bars [start, end)."""
    fwd = forward_returns(close, horizon)
    n = len(close)
    labeled_end = n - horizon
    if labeled_end - start < 60:
        return None
    sc, fr = points.iloc[start:labeled_end], fwd.iloc[start:labeled_end]
    buy, sell = sc >= buy_thr, sc <= -buy_thr

    def hit(mask, up):
        m = mask & fr.notna()
        if m.sum() == 0:
            return None
        return float((fr[m] > 0).mean() if up else (fr[m] < 0).mean())

    sim = follow_verdicts(points, close, start, buy_thr, cost)
    return {
        "test_period": [close.index[start].strftime("%Y-%m-%d"), close.index[n - 1].strftime("%Y-%m-%d")],
        "horizon_days": horizon,
        "base_up_rate": float((fr > 0).mean()),
        "buy_days": int(buy.sum()),
        "buy_hit_rate": hit(buy, True),
        "sell_days": int(sell.sum()),
        "sell_hit_rate": hit(sell, False),
        "buy_avg_return": float(fr[buy].mean()) if buy.any() else None,
        "sell_avg_return": float(fr[sell].mean()) if sell.any() else None,
        **sim,
    }


def follow_verdicts(score: pd.Series, close: pd.Series, start: int, buy_thr: float,
                    cost: float) -> Dict[str, Any]:
    """Long-only simulation of a user who buys on BUY, exits on SELL and does nothing on HOLD.

    Decisions use the close of day t and earn the return from t to t+1. Each
    entry and exit pays `cost`. Stops and targets are not simulated.
    """
    n = len(close)
    rets = close.pct_change().shift(-1).to_numpy()
    s_arr = score.to_numpy()
    pos, equity, bh = 0, 1.0, 1.0
    curve, trades, entry_eq = [], [], None
    peak, max_dd, bh_peak, bh_dd, days_in = 1.0, 0.0, 1.0, 0.0, 0
    for t in range(start, n - 1):
        s = s_arr[t]
        new_pos = pos if np.isnan(s) else (1 if s >= buy_thr else (0 if s <= -buy_thr else pos))
        if new_pos != pos:
            equity *= 1 - cost
            if new_pos == 1:
                entry_eq = equity
            elif entry_eq is not None:
                trades.append(equity / entry_eq - 1)
            pos = new_pos
        r = rets[t] if not np.isnan(rets[t]) else 0.0
        equity *= 1 + pos * r
        bh *= 1 + r
        days_in += pos
        peak, bh_peak = max(peak, equity), max(bh_peak, bh)
        max_dd, bh_dd = min(max_dd, equity / peak - 1), min(bh_dd, bh / bh_peak - 1)
        curve.append({"time": close.index[t + 1].strftime("%Y-%m-%d"),
                      "strategy": round((equity - 1) * 100, 2), "buy_hold": round((bh - 1) * 100, 2)})
    if pos == 1 and entry_eq is not None:
        trades.append(equity / entry_eq - 1)
    return {
        "strategy_return": float(equity - 1),
        "buy_hold_return": float(bh - 1),
        "max_drawdown": float(max_dd),
        "buy_hold_max_drawdown": float(bh_dd),
        "time_in_market": days_in / max(1, n - 1 - start),
        "trades": len(trades),
        "trade_win_rate": float(np.mean([x > 0 for x in trades])) if trades else None,
        "curve": curve,
    }


def stock_validation(raw: pd.DataFrame, active: pd.DataFrame, close: pd.Series, horizon: int, warmup: int,
                     prior: Optional[Dict[str, Any]], knots: Optional[list], prior_end: Optional[str],
                     buy_thr: float, cost: float, points: Optional[pd.Series] = None) -> Optional[Dict[str, Any]]:
    """Out-of-sample check on this stock.

    `points` are the engine's own score series (with regime edges when those are
    in use); passing them guarantees the replay scores exactly as the live verdict.

    With a pooled prior the weights are fixed by data up to `prior_end`, so the
    test window is everything after it. Without one, weights are re-estimated on
    the first 60% of this stock's history and tested on the rest.
    """
    n = len(close)
    if prior is not None and prior_end:
        start = int(np.searchsorted(close.index.values, np.datetime64(pd.Timestamp(prior_end)), side="right"))
        start = max(start, warmup)
        if points is not None:
            pts = points
        else:
            rel = signal_reliability(raw, forward_returns(close, horizon), horizon, start=warmup, prior=prior)
            pts = scoring.score_series(active, rel, knots)["points"]
        mode = "pooled weights fitted on data up to " + prior_end
    else:
        labeled_end = n - horizon
        if labeled_end - warmup < 250:
            return None
        start = warmup + int(0.6 * (labeled_end - warmup))
        fwd = forward_returns(close, horizon)
        rel = signal_reliability(raw, fwd, horizon, start=warmup, end=start - horizon)
        train = scoring.score_series(active.iloc[:start], rel, None)
        pts = scoring.score_series(active, rel, train["knots"])["points"]
        mode = "weights fitted on this stock's first 60% of history"
    res = validate_verdicts(pts, close, horizon, start, buy_thr, cost)
    if res:
        res["mode"] = mode
    return res
