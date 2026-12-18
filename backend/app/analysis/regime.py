"""Market mood (regime) from the benchmark index, and regime-specific signal edges.

Regime on each day, from the index close b, its 50-day and 200-day averages:
  bull     b > SMA200 and SMA50 > SMA200
  bear     b < SMA200 and SMA50 < SMA200
  neutral  anything else

Signals behave differently by regime (breakouts work better in bull markets,
oversold bounces fail more often in bear markets). Calibration measures each
signal's edge separately per regime and shrinks it toward the all-regime edge
with SHRINK_K effective samples, so a thinly-sampled regime cannot swing the
score on noise. Calibration only switches scoring to per-regime edges when that
beat the single global edge on a held-out period (see app/calibrate.py).
"""
from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

REGIMES = ("bull", "neutral", "bear")
SHRINK_K = 200.0
LABELS = {"bull": "Bull market", "neutral": "Mixed market", "bear": "Bear market"}


def labels(bench: Optional[pd.DataFrame], index: pd.DatetimeIndex) -> Optional[pd.Series]:
    """Regime label per bar of `index` ('' where the index has under 200 bars of history)."""
    if bench is None or bench.empty:
        return None
    b = bench["Close"].reindex(index, method="ffill")
    b200, b50 = b.rolling(200).mean(), b.rolling(50).mean()
    lab = np.select([(b > b200) & (b50 > b200), (b < b200) & (b50 < b200)], ["bull", "bear"], "neutral")
    out = pd.Series(lab, index=index, dtype=object)
    out[b200.isna().to_numpy()] = ""
    return out


def shrink(regime_edges: Dict[str, Any], global_edges: Dict[str, Any], horizon: int,
           kinds: Dict[str, str]) -> Dict[str, Any]:
    """Blend each regime's edge toward the global edge: (n_eff*e_r + K*e_g) / (n_eff + K).

    State signals hold for many overlapping days, so their effective sample count
    is days / horizon (the same convention as backtest.signal_reliability).
    """
    out: Dict[str, Any] = {}
    for sid, g in global_edges.items():
        r = regime_edges.get(sid, {})
        div = float(horizon) if kinds.get(sid) == "state" else 1.0
        sides = {}
        for side, gs in g.items():
            rs = r.get(side)
            if not rs or not rs.get("n"):
                sides[side] = {"edge": gs["edge"], "n": 0}
                continue
            n_eff = rs["n"] / div
            e = (n_eff * rs["edge"] + SHRINK_K * gs["edge"]) / (n_eff + SHRINK_K)
            sides[side] = {"edge": round(float(e), 5), "n": int(rs["n"]), "raw_edge": rs["edge"]}
        out[sid] = sides
    return out


def current(bench: Optional[pd.DataFrame]) -> Optional[Dict[str, Any]]:
    """Today's regime with the numbers behind it, for display."""
    if bench is None or len(bench) < 200:
        return None
    b = bench["Close"]
    b200, b50 = b.rolling(200).mean(), b.rolling(50).mean()
    lab = labels(bench, bench.index)
    key = str(lab.iloc[-1])
    if not key:
        return None
    since = lab[lab != key]
    start = since.index[-1] if len(since) else lab.index[0]
    days = int((lab.index > start).sum())
    return {"key": key, "label": LABELS[key],
            "index_vs_200d": float(b.iloc[-1] / b200.iloc[-1] - 1),
            "sma50_vs_200d": float(b50.iloc[-1] / b200.iloc[-1] - 1),
            "days": days}
