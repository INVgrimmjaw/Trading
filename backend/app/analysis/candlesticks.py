"""Candlestick pattern detection (vectorised).

Reversal patterns only count when the trend they reverse is present: a hammer
after a decline is bullish, the same shape after a rally is a hanging man. This
context filter removes most of the noise that makes raw candlestick scanners weak.

Each function returns a Series in {-1, 0, +1} (or fractional strength) on the
bar that completes the pattern.
"""
from typing import Dict, Tuple

import numpy as np
import pandas as pd


def _parts(df: pd.DataFrame):
    o, h, l, c = df["Open"], df["High"], df["Low"], df["Close"]
    body = (c - o).abs()
    rng = (h - l).replace(0, np.nan)
    upper = h - np.maximum(o, c)
    lower = np.minimum(o, c) - l
    bull = c > o
    bear = c < o
    avg_body = body.rolling(20, min_periods=10).mean()
    return o, h, l, c, body, rng, upper, lower, bull, bear, avg_body


def _context(c: pd.Series):
    """Prior trend measured up to the previous bar."""
    prev = c.shift(1)
    sma10 = c.rolling(10).mean().shift(1)
    down = (prev < sma10) & (prev < c.shift(6))
    up = (prev > sma10) & (prev > c.shift(6))
    return down.fillna(False), up.fillna(False)


def detect(df: pd.DataFrame) -> Dict[str, pd.Series]:
    o, h, l, c, body, rng, upper, lower, bull, bear, avg_body = _parts(df)
    down, up = _context(c)
    long_body = body > avg_body
    small_body = body < 0.5 * avg_body
    zeros = pd.Series(0.0, index=df.index)

    def sig(bull_mask, bear_mask, strength=1.0):
        s = zeros.copy()
        s[bull_mask.fillna(False)] = strength
        s[bear_mask.fillna(False)] = -strength
        return s

    hammer_shape = (lower >= 2 * body) & (upper <= 0.25 * rng) & (body >= 0.05 * rng)
    inv_shape = (upper >= 2 * body) & (lower <= 0.25 * rng) & (body >= 0.05 * rng)

    o1, c1, h1, l1 = o.shift(1), c.shift(1), h.shift(1), l.shift(1)
    body1, bull1, bear1 = body.shift(1), bull.shift(1, fill_value=False), bear.shift(1, fill_value=False)
    o2, c2 = o.shift(2), c.shift(2)
    body2, bull2, bear2 = body.shift(2), bull.shift(2, fill_value=False), bear.shift(2, fill_value=False)
    avg1 = avg_body.shift(1)
    avg2 = avg_body.shift(2)

    engulf_bull = bear1 & bull & (o <= c1) & (c >= o1) & (body > body1)
    engulf_bear = bull1 & bear & (o >= c1) & (c <= o1) & (body > body1)

    mid1 = (o1 + c1) / 2
    piercing = bear1 & (body1 > avg1) & bull & (o < c1) & (c > mid1) & (c < o1)
    dark_cloud = bull1 & (body1 > avg1) & bear & (o > c1) & (c < mid1) & (c > o1)

    mid2 = (o2 + c2) / 2
    star_small = body1 < 0.35 * body2
    morning = bear2 & (body2 > avg2) & star_small & bull & (c > mid2)
    evening = bull2 & (body2 > avg2) & star_small & bear & (c < mid2)

    small_upper = upper < 0.3 * body
    small_lower = lower < 0.3 * body
    soldiers = (bull & bull1 & bull2 & (c > c1) & (c1 > c2) & (o > o1) & (o <= c1) & (o1 <= c2)
                & long_body & (body1 > 0.5 * avg1) & small_upper)
    crows = (bear & bear1 & bear2 & (c < c1) & (c1 < c2) & (o < o1) & (o >= c1) & (o1 >= c2)
             & long_body & (body1 > 0.5 * avg1) & small_lower)

    harami_bull = bear1 & (body1 > avg1) & bull & (o > c1) & (c < o1) & (body < 0.5 * body1)
    harami_bear = bull1 & (body1 > avg1) & bear & (o < c1) & (c > o1) & (body < 0.5 * body1)

    marubozu = (body > 1.5 * avg_body) & (upper < 0.05 * rng) & (lower < 0.05 * rng)

    doji = body <= 0.08 * rng
    dragonfly = doji & (lower >= 0.6 * rng) & (upper <= 0.1 * rng)
    gravestone = doji & (upper >= 0.6 * rng) & (lower <= 0.1 * rng)

    gap_up = (l > h1) & (c > o) & (df["Volume"] > df["Volume"].rolling(20).mean())
    gap_down = (h < l1) & (c < o) & (df["Volume"] > df["Volume"].rolling(20).mean())

    return {
        "cdl_hammer": sig(hammer_shape & down, hammer_shape & False),
        "cdl_hanging_man": sig(hammer_shape & False, hammer_shape & up),
        "cdl_inverted_hammer": sig(inv_shape & down, inv_shape & False),
        "cdl_shooting_star": sig(inv_shape & False, inv_shape & up),
        "cdl_engulfing": sig(engulf_bull & down, engulf_bear & up),
        "cdl_piercing_darkcloud": sig(piercing & down, dark_cloud & up),
        "cdl_star": sig(morning & down.shift(1, fill_value=False), evening & up.shift(1, fill_value=False)),
        "cdl_three_soldiers_crows": sig(soldiers, crows),
        "cdl_harami": sig(harami_bull & down, harami_bear & up),
        "cdl_marubozu": sig(marubozu & bull, marubozu & bear),
        "cdl_doji_reversal": sig(dragonfly & down, gravestone & up),
        "gap": sig(gap_up, gap_down),
    }


# Display names for the bullish / bearish side of each detector.
NAMES: Dict[str, Tuple[str, str]] = {
    "cdl_hammer": ("Hammer", "Hammer"),
    "cdl_hanging_man": ("Hanging man", "Hanging man"),
    "cdl_inverted_hammer": ("Inverted hammer", "Inverted hammer"),
    "cdl_shooting_star": ("Shooting star", "Shooting star"),
    "cdl_engulfing": ("Bullish engulfing", "Bearish engulfing"),
    "cdl_piercing_darkcloud": ("Piercing line", "Dark cloud cover"),
    "cdl_star": ("Morning star", "Evening star"),
    "cdl_three_soldiers_crows": ("Three white soldiers", "Three black crows"),
    "cdl_harami": ("Bullish harami", "Bearish harami"),
    "cdl_marubozu": ("Bullish marubozu", "Bearish marubozu"),
    "cdl_doji_reversal": ("Dragonfly doji", "Gravestone doji"),
    "gap": ("Gap up on volume", "Gap down on volume"),
}
