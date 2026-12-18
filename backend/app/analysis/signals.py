"""Signal catalog: turns indicators and patterns into per-bar votes in [-1, +1].

Two kinds of signal:
  state  - a condition that holds over time (price above SMA200, supertrend up).
  event  - something that happens on one bar (MACD crossover, engulfing candle).
           Events stay active for `window` bars after they fire, fading linearly.
"""
from typing import Any, Callable, Dict, Optional

import numpy as np
import pandas as pd

from . import candlesticks

CATEGORIES = {
    "trend": {"label": "Trend"},
    "momentum": {"label": "Momentum"},
    "pattern": {"label": "Chart patterns & price action"},
    "candlestick": {"label": "Candlestick patterns"},
    "volume": {"label": "Volume"},
    "volatility": {"label": "Volatility"},
    "market": {"label": "Higher timeframe & market"},
}


def _m(name, category, kind, window=1):
    return {"name": name, "category": category, "kind": kind, "window": window}


META: Dict[str, Dict[str, Any]] = {
    # Trend
    "trend_sma200": _m("Price vs 200-day average", "trend", "state"),
    "ema_alignment": _m("Moving-average alignment (20/50/200)", "trend", "state"),
    "adx_trend": _m("ADX trend strength (+DI/-DI)", "trend", "state"),
    "supertrend": _m("Supertrend (10, 3)", "trend", "state"),
    "ichimoku": _m("Ichimoku cloud", "trend", "state"),
    "market_structure": _m("Swing structure (higher highs/lows)", "trend", "state"),
    "ma_cross": _m("Golden / death cross (50/200)", "trend", "event", 10),
    "supertrend_flip": _m("Supertrend flip", "trend", "event", 3),
    # Momentum
    "rsi_reversal": _m("RSI exits oversold / overbought", "momentum", "event", 3),
    "rsi_momentum": _m("RSI momentum zone", "momentum", "state"),
    "macd_cross": _m("MACD signal-line crossover", "momentum", "event", 3),
    "macd_state": _m("MACD histogram", "momentum", "state"),
    "stoch_cross": _m("Stochastic crossover in extreme zone", "momentum", "event", 3),
    "rsi_divergence": _m("RSI divergence", "momentum", "event", 5),
    "relative_strength": _m("Relative strength vs index (3 months)", "momentum", "state"),
    # Chart patterns / price action
    "donchian_breakout": _m("55-day breakout / breakdown", "pattern", "event", 5),
    "sr_bounce": _m("Support bounce / resistance rejection", "pattern", "event", 3),
    "double_pattern": _m("Double bottom / double top", "pattern", "event", 10),
    "head_shoulders": _m("Head & shoulders", "pattern", "event", 10),
    "triangle_bias": _m("Triangle (ascending / descending)", "pattern", "state"),
    "triangle_breakout": _m("Triangle breakout", "pattern", "event", 5),
    "gap": _m("Gap on volume", "pattern", "event", 2),
    # Candlesticks
    "cdl_hammer": _m("Hammer", "candlestick", "event", 3),
    "cdl_hanging_man": _m("Hanging man", "candlestick", "event", 3),
    "cdl_inverted_hammer": _m("Inverted hammer", "candlestick", "event", 3),
    "cdl_shooting_star": _m("Shooting star", "candlestick", "event", 3),
    "cdl_engulfing": _m("Engulfing", "candlestick", "event", 3),
    "cdl_piercing_darkcloud": _m("Piercing line / dark cloud cover", "candlestick", "event", 3),
    "cdl_star": _m("Morning / evening star", "candlestick", "event", 3),
    "cdl_three_soldiers_crows": _m("Three white soldiers / black crows", "candlestick", "event", 3),
    "cdl_harami": _m("Harami", "candlestick", "event", 3),
    "cdl_marubozu": _m("Marubozu", "candlestick", "event", 2),
    "cdl_doji_reversal": _m("Dragonfly / gravestone doji", "candlestick", "event", 2),
    # Volume
    "obv_trend": _m("On-balance volume trend", "volume", "state"),
    "volume_surge": _m("Volume surge (2x average)", "volume", "event", 3),
    "delivery_surge": _m("Delivery % surge (NSE)", "volume", "event", 5),
    # Volatility
    "bb_reversion": _m("Bollinger band re-entry", "volatility", "event", 3),
    "bb_squeeze": _m("Bollinger squeeze breakout", "volatility", "event", 5),
    # Higher timeframe / market
    "weekly_trend": _m("Weekly trend (EMA20 + MACD)", "market", "state"),
    "market_regime": _m("Market index regime", "market", "state"),
}


def _clip(s: pd.Series) -> pd.Series:
    return s.clip(-1, 1)


def _cross_up(a: pd.Series, b) -> pd.Series:
    return (a > b) & (a.shift(1) <= (b.shift(1) if isinstance(b, pd.Series) else b))


def _cross_down(a: pd.Series, b) -> pd.Series:
    return (a < b) & (a.shift(1) >= (b.shift(1) if isinstance(b, pd.Series) else b))


def _from_masks(index, bull, bear, bull_val=1.0, bear_val=-1.0) -> pd.Series:
    s = pd.Series(0.0, index=index)
    s[bull.fillna(False)] = bull_val
    s[bear.fillna(False)] = bear_val
    return s


def delivery_signal(delivery: pd.Series, ret1: pd.Series) -> pd.Series:
    """+1/-1 when today's delivery % is unusually high (z > 1 vs 20 days) on an up/down day.

    High delivery means more buyers took the shares home instead of trading them
    intraday; on an up day that reads as accumulation, on a down day as distribution.
    """
    d = delivery.reindex(ret1.index)
    mean = d.rolling(20, min_periods=15).mean().shift(1)
    std = d.rolling(20, min_periods=15).std().shift(1)
    z = (d - mean) / std.replace(0, np.nan)
    strength = ((z - 1) / 2).clip(0, 1)
    return (np.sign(ret1) * strength).where(z.notna())


def build(ind: pd.DataFrame, structure: Dict[str, Any], weekly: pd.DataFrame,
          bench: Optional[pd.DataFrame], delivery: Optional[pd.Series] = None) -> pd.DataFrame:
    """Raw signal values per bar. NaN means not enough history yet.

    `delivery` is NSE delivery % by date; without it the delivery signal is omitted.
    """
    idx = ind.index
    c = ind["Close"]
    out: Dict[str, pd.Series] = {}

    # --- Trend -------------------------------------------------------------
    out["trend_sma200"] = _clip((c / ind["sma200"] - 1) / 0.05)

    e20, e50, s200 = ind["ema20"], ind["ema50"], ind["sma200"]
    align = (np.sign(e20 - e50) * 0.5 + np.sign(e50 - s200) * 0.5)
    out["ema_alignment"] = align.where(s200.notna())

    adx_strength = ((ind["adx"] - 20) / 20).clip(0, 1)
    out["adx_trend"] = (np.sign(ind["pdi"] - ind["mdi"]) * adx_strength).where(ind["adx"].notna())

    st = ind["st_dir"].replace(0, np.nan)
    out["supertrend"] = st
    out["supertrend_flip"] = _from_masks(idx, (st == 1) & (st.shift(1) == -1), (st == -1) & (st.shift(1) == 1))

    top = np.maximum(ind["ichi_span_a"], ind["ichi_span_b"])
    bot = np.minimum(ind["ichi_span_a"], ind["ichi_span_b"])
    tk = ind["ichi_tenkan"] > ind["ichi_kijun"]
    above, below = c > top, c < bot
    ichi = pd.Series(np.select([above & tk, above, below & ~tk, below], [1.0, 0.5, -1.0, -0.5], 0.0), index=idx)
    out["ichimoku"] = ichi.where(ind["ichi_span_b"].notna())

    s50 = ind["sma50"]
    out["ma_cross"] = _from_masks(idx, _cross_up(s50, s200), _cross_down(s50, s200))

    out["market_structure"] = structure["signals"]["market_structure"]

    # --- Momentum ----------------------------------------------------------
    r = ind["rsi"]
    out["rsi_reversal"] = _from_masks(idx, _cross_up(r, 30), _cross_down(r, 70))
    out["rsi_momentum"] = _clip((r - 50) / 20).where(r.notna())

    m, sgl, hist = ind["macd"], ind["macd_signal"], ind["macd_hist"]
    out["macd_cross"] = _from_masks(
        idx, _cross_up(m, sgl), _cross_down(m, sgl)) * np.where(
        (_cross_up(m, sgl) & (m < 0)) | (_cross_down(m, sgl) & (m > 0)), 1.0, 0.7)
    rising = hist > hist.shift(1)
    macd_state = pd.Series(np.select(
        [(hist > 0) & rising, hist > 0, (hist < 0) & ~rising, hist < 0], [1.0, 0.3, -1.0, -0.3], 0.0), index=idx)
    out["macd_state"] = macd_state.where(hist.notna())

    k, d = ind["stoch_k"], ind["stoch_d"]
    out["stoch_cross"] = _from_masks(idx, _cross_up(k, d) & (d < 20), _cross_down(k, d) & (d > 80))
    out["rsi_divergence"] = structure["signals"]["rsi_divergence"]

    if bench is not None and not bench.empty:
        b = bench["Close"].reindex(idx, method="ffill")
        diff = c.pct_change(63) - b.pct_change(63)
        out["relative_strength"] = _clip(diff / 0.15)
        b200, b50 = b.rolling(200).mean(), b.rolling(50).mean()
        regime = pd.Series(np.select([(b > b200) & (b50 > b200), (b < b200) & (b50 < b200)], [1.0, -1.0], 0.0),
                           index=idx)
        out["market_regime"] = regime.where(b200.notna())

    # --- Chart patterns / price action --------------------------------------
    vr = ind["vol_ratio"]
    brk_up = c > ind["hh55_prev"]
    brk_dn = c < ind["ll55_prev"]
    # Only the first close beyond the 55-day range counts, not every day after.
    brk_up_first = brk_up & ~brk_up.shift(1, fill_value=False)
    brk_dn_first = brk_dn & ~brk_dn.shift(1, fill_value=False)
    strength = np.where(vr >= 1.5, 1.0, 0.7)
    out["donchian_breakout"] = _from_masks(idx, brk_up_first, brk_dn_first) * strength
    for col in ("sr_bounce", "double_pattern", "head_shoulders", "triangle_bias", "triangle_breakout"):
        out[col] = structure["signals"][col]

    # --- Candlesticks ------------------------------------------------------
    for name, series in candlesticks.detect(ind).items():
        out[name] = series

    # --- Volume -------------------------------------------------------------
    vol20 = ind["vol_avg20"]
    obv_slope = ind["obv"] - ind["obv"].shift(20)
    out["obv_trend"] = _clip(obv_slope / (vol20 * 10).replace(0, np.nan))
    move = ind["ret1"].abs() * c
    surge = (vr >= 2.0) & (move >= 0.5 * ind["atr"])
    out["volume_surge"] = _from_masks(idx, surge & (ind["ret1"] > 0), surge & (ind["ret1"] < 0))
    if delivery is not None and len(delivery):
        out["delivery_surge"] = delivery_signal(delivery, ind["ret1"])

    # --- Volatility --------------------------------------------------------
    lo, up = ind["bb_lower"], ind["bb_upper"]
    out["bb_reversion"] = _from_masks(idx, (c > lo) & (c.shift(1) < lo.shift(1)), (c < up) & (c.shift(1) > up.shift(1)))
    bw = ind["bb_width"]
    squeeze = bw.shift(1) <= bw.shift(1).rolling(120, min_periods=60).quantile(0.10)
    out["bb_squeeze"] = _from_masks(idx, squeeze & (c > up), squeeze & (c < lo))

    # --- Higher timeframe ---------------------------------------------------
    out["weekly_trend"] = weekly["wk_trend"]

    df = pd.DataFrame(out, index=idx)
    return df[[col for col in META if col in df.columns]]


def apply_windows(raw: pd.DataFrame) -> pd.DataFrame:
    """Keep event signals active for `window` bars, fading linearly."""
    active = raw.copy()
    for col in raw.columns:
        meta = META[col]
        if meta["kind"] != "event" or meta["window"] <= 1:
            continue
        w = meta["window"]
        base = raw[col].fillna(0.0)
        acc = pd.Series(0.0, index=raw.index)
        for k in range(w):
            acc = acc + base.shift(k).fillna(0.0) * (1 - k / w)
        active[col] = acc.clip(-1, 1)
    return active


def describe(sid: str, value: float, row: pd.Series, bars_ago: int = 0) -> str:
    """One-line human explanation of a signal's current reading."""
    up = value > 0
    ago = "" if bars_ago <= 0 else (" (1 bar ago)" if bars_ago == 1 else f" ({bars_ago} bars ago)")
    f: Dict[str, Callable[[], str]] = {
        "trend_sma200": lambda: f"Close {row.Close:.2f} is {abs(row.Close / row.sma200 - 1) * 100:.1f}% "
                                f"{'above' if up else 'below'} the 200-day average {row.sma200:.2f}",
        "ema_alignment": lambda: f"EMA20 {row.ema20:.2f}, EMA50 {row.ema50:.2f}, SMA200 {row.sma200:.2f}: "
                                 + ("bullish stack" if value >= 1 else "bearish stack" if value <= -1 else "mixed"),
        "adx_trend": lambda: f"ADX {row.adx:.0f} with +DI {row.pdi:.0f} / -DI {row.mdi:.0f}"
                             + (" (no strong trend)" if value == 0 else ""),
        "supertrend": lambda: f"Supertrend is {'up' if up else 'down'}; line at {row.st_line:.2f}",
        "supertrend_flip": lambda: f"Supertrend flipped {'up' if up else 'down'}{ago}",
        "ichimoku": lambda: "Price " + ("above" if up else "below" if value < 0 else "inside") + " the Ichimoku cloud"
                            + ("; tenkan/kijun disagree" if abs(value) == 0.5 else ""),
        "ma_cross": lambda: f"{'Golden' if up else 'Death'} cross: SMA50 crossed "
                            f"{'above' if up else 'below'} SMA200{ago}",
        "market_structure": lambda: {1.0: "Higher highs and higher lows", -1.0: "Lower highs and lower lows",
                                     -0.5: "Uptrend structure broken (closed below last swing low)",
                                     0.5: "Downtrend structure broken (closed above last swing high)"}.get(
            value, "No clear swing structure"),
        "rsi_reversal": lambda: f"RSI crossed {'up out of oversold (30)' if up else 'down out of overbought (70)'}{ago}; "
                                f"now {row.rsi:.0f}",
        "rsi_momentum": lambda: f"RSI(14) at {row.rsi:.0f}",
        "macd_cross": lambda: f"MACD crossed {'above' if up else 'below'} its signal line{ago}",
        "macd_state": lambda: f"MACD histogram {row.macd_hist:+.2f}, "
                              f"{'expanding' if abs(value) == 1 else 'contracting'}",
        "stoch_cross": lambda: f"Stochastic %K crossed {'up in oversold' if up else 'down in overbought'} zone{ago}",
        "rsi_divergence": lambda: f"{'Bullish' if up else 'Bearish'} RSI divergence{ago}",
        "relative_strength": lambda: f"{'Outperforming' if up else 'Underperforming'} the index over 3 months",
        "market_regime": lambda: "Index above its 200-day average" if up else (
            "Index below its 200-day average" if value < 0 else "Index trend mixed"),
        "donchian_breakout": lambda: f"Closed {'above the 55-day high' if up else 'below the 55-day low'}{ago}",
        "sr_bounce": lambda: f"{'Bounced off support' if up else 'Rejected at resistance'}{ago}",
        "double_pattern": lambda: f"{'Double bottom breakout' if up else 'Double top breakdown'}{ago}",
        "head_shoulders": lambda: f"{'Inverse head & shoulders breakout' if up else 'Head & shoulders breakdown'}{ago}",
        "triangle_bias": lambda: f"Inside an {'ascending' if up else 'descending'} triangle",
        "triangle_breakout": lambda: f"Triangle {'breakout' if up else 'breakdown'}{ago}",
        "obv_trend": lambda: f"On-balance volume {'rising' if up else 'falling'} over 20 bars "
                             f"({'accumulation' if up else 'distribution'})",
        "volume_surge": lambda: f"Volume surge on a {'rising' if up else 'falling'} bar{ago}",
        "delivery_surge": lambda: f"Unusually high delivery % on a {'rising' if up else 'falling'} day{ago} "
                                  f"({'accumulation' if up else 'distribution'})",
        "bb_reversion": lambda: f"Closed back {'above the lower' if up else 'below the upper'} Bollinger band{ago}",
        "bb_squeeze": lambda: f"Volatility squeeze broke {'up' if up else 'down'}{ago}",
        "weekly_trend": lambda: "Weekly trend " + ("up" if value >= 1 else "down" if value <= -1 else "mixed"),
    }
    if sid in candlesticks.NAMES:
        bull_name, bear_name = candlesticks.NAMES[sid]
        return f"{bull_name if up else bear_name}{ago}"
    try:
        return f.get(sid, lambda: META[sid]["name"])()
    except Exception:
        return META[sid]["name"]
