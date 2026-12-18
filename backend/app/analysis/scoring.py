"""Turn signal votes into one technical score.

Each active signal contributes  value x edge, where `edge` is how much more often
than the base rate price moved in that signal's direction afterwards (pooled
across a basket of stocks, see app/calibrate.py). A signal whose edge is
negative therefore votes AGAINST its textbook direction: in large caps 2014-2024,
for example, "price below the 200-day average" was followed by rises slightly
more often than usual (mean reversion), so it counts as mildly bullish.

The raw sum is in "percentage points of excess hit rate". It is mapped to a
-100..100 score with quantile knots from the calibration period, so +20 means
"stronger than 70% of historical readings" and +45 "stronger than 90%".
"""
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from .signals import CATEGORIES, META

KNOT_QUANTILES = [0.01, 0.10, 0.30, 0.50, 0.70, 0.90, 0.99]
KNOT_POINTS = [-100.0, -45.0, -20.0, 0.0, 20.0, 45.0, 100.0]


def contributions(active: pd.DataFrame, reliability: Dict[str, Any], regime: Optional[pd.Series] = None,
                  regime_edges: Optional[Dict[str, Any]] = None) -> pd.DataFrame:
    """Per-signal, per-bar contribution value x edge (in hit-rate units).

    With `regime` labels and `regime_edges` ({regime: {sid: {bull: {edge}, bear: {edge}}}}),
    each bar uses the edge measured in that bar's market regime.
    """
    out = {}
    lab = regime.to_numpy() if regime is not None and regime_edges else None
    for sid in active.columns:
        rel = reliability.get(sid)
        if not rel:
            continue
        v = active[sid].fillna(0.0).to_numpy()
        eb = np.full(len(v), float(rel["bull"]["used_edge"]))
        er = np.full(len(v), float(rel["bear"]["used_edge"]))
        if lab is not None:
            for r, edges in regime_edges.items():
                e = edges.get(sid)
                if not e:
                    continue
                m = lab == r
                if "bull" in e:
                    eb[m] = e["bull"]["edge"]
                if "bear" in e:
                    er[m] = e["bear"]["edge"]
        out[sid] = pd.Series(np.where(v > 0, v * eb, np.where(v < 0, v * er, 0.0)), index=active.index)
    return pd.DataFrame(out, index=active.index)


def raw_scores(contrib: pd.DataFrame) -> pd.DataFrame:
    """Category sums and `total`, in hit-rate units."""
    cats = {}
    for cat in CATEGORIES:
        cols = [s for s in contrib.columns if META[s]["category"] == cat]
        if cols:
            cats[cat] = contrib[cols].sum(axis=1)
    out = pd.DataFrame(cats, index=contrib.index)
    out["total"] = out.sum(axis=1)
    return out


def knots_from(values: pd.Series) -> List[float]:
    v = values.dropna().to_numpy()
    if len(v) < 50:
        return [-0.10, -0.04, -0.015, 0.0, 0.015, 0.04, 0.10]
    q = np.quantile(v, KNOT_QUANTILES)
    return list(np.maximum.accumulate(q + np.arange(len(q)) * 1e-9))  # strictly increasing


def to_points(raw: pd.Series, knots: List[float]) -> pd.Series:
    return pd.Series(np.interp(raw.to_numpy(), knots, KNOT_POINTS), index=raw.index)


def center_slope(knots: List[float]) -> float:
    """Points per raw unit around the middle of the scale (for showing contributions)."""
    return (KNOT_POINTS[4] - KNOT_POINTS[2]) / max(knots[4] - knots[2], 1e-9)


def verdict(score: float, buy: float, strong: float) -> str:
    if score >= strong:
        return "STRONG BUY"
    if score >= buy:
        return "BUY"
    if score <= -strong:
        return "STRONG SELL"
    if score <= -buy:
        return "SELL"
    return "HOLD"


def score_series(active: pd.DataFrame, reliability: Dict[str, Any], knots: Optional[List[float]],
                 regime: Optional[pd.Series] = None, regime_edges: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    contrib = contributions(active, reliability, regime, regime_edges)
    raw = raw_scores(contrib)
    k = knots or knots_from(raw["total"])
    return {"contrib": contrib, "raw": raw, "points": to_points(raw["total"], k), "knots": k}
