"""Technical indicators. Every value at bar t uses only bars <= t (no look-ahead)."""
import numpy as np
import pandas as pd


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def wilder(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean()


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    gain = wilder(delta.clip(lower=0), n)
    loss = wilder(-delta.clip(upper=0), n)
    rs = gain / loss.replace(0, np.nan)
    out = 100 - 100 / (1 + rs)
    return out.where(~((loss == 0) & gain.notna()), 100.0)


def true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    prev = close.shift(1)
    return pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)


def atr(high, low, close, n: int = 14) -> pd.Series:
    return wilder(true_range(high, low, close), n)


def adx(high, low, close, n: int = 14):
    up = high.diff()
    down = -low.diff()
    plus_dm = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=high.index)
    minus_dm = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=high.index)
    a = atr(high, low, close, n)
    pdi = 100 * wilder(plus_dm, n) / a
    mdi = 100 * wilder(minus_dm, n) / a
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return wilder(dx, n), pdi, mdi


def supertrend(high, low, close, n: int = 10, mult: float = 3.0):
    a = atr(high, low, close, n).to_numpy()
    hl2 = ((high + low) / 2).to_numpy()
    c = close.to_numpy()
    upper, lower = hl2 + mult * a, hl2 - mult * a
    size = len(c)
    fu, fl = np.full(size, np.nan), np.full(size, np.nan)
    direction, line = np.zeros(size), np.full(size, np.nan)
    for i in range(size):
        if np.isnan(a[i]):
            continue
        if i == 0 or np.isnan(fu[i - 1]):
            fu[i], fl[i], direction[i] = upper[i], lower[i], 1
            line[i] = fl[i]
            continue
        fu[i] = upper[i] if (upper[i] < fu[i - 1] or c[i - 1] > fu[i - 1]) else fu[i - 1]
        fl[i] = lower[i] if (lower[i] > fl[i - 1] or c[i - 1] < fl[i - 1]) else fl[i - 1]
        if direction[i - 1] == 1:
            direction[i] = -1 if c[i] < fl[i] else 1
        else:
            direction[i] = 1 if c[i] > fu[i] else -1
        line[i] = fl[i] if direction[i] == 1 else fu[i]
    return pd.Series(line, index=close.index), pd.Series(direction, index=close.index)


def compute(df: pd.DataFrame) -> pd.DataFrame:
    """Add every indicator the signal layer needs as columns of a copy of df."""
    out = df.copy()
    o, h, l, c, v = out["Open"], out["High"], out["Low"], out["Close"], out["Volume"]

    out["sma20"], out["sma50"], out["sma200"] = sma(c, 20), sma(c, 50), sma(c, 200)
    out["ema20"], out["ema50"] = ema(c, 20), ema(c, 50)
    out["rsi"] = rsi(c, 14)

    macd_line = ema(c, 12) - ema(c, 26)
    out["macd"], out["macd_signal"] = macd_line, ema(macd_line, 9)
    out["macd_hist"] = out["macd"] - out["macd_signal"]

    mid = sma(c, 20)
    sd = c.rolling(20, min_periods=20).std(ddof=0)
    out["bb_mid"], out["bb_upper"], out["bb_lower"] = mid, mid + 2 * sd, mid - 2 * sd
    width = out["bb_upper"] - out["bb_lower"]
    out["bb_pctb"] = (c - out["bb_lower"]) / width.replace(0, np.nan)
    out["bb_width"] = width / mid

    out["atr"] = atr(h, l, c, 14)

    ll14, hh14 = l.rolling(14).min(), h.rolling(14).max()
    fast_k = 100 * (c - ll14) / (hh14 - ll14).replace(0, np.nan)
    out["stoch_k"] = fast_k.rolling(3).mean()
    out["stoch_d"] = out["stoch_k"].rolling(3).mean()

    out["adx"], out["pdi"], out["mdi"] = adx(h, l, c, 14)

    out["obv"] = (np.sign(c.diff()).fillna(0) * v).cumsum()
    out["vol_avg20"] = sma(v, 20)
    out["vol_ratio"] = v / out["vol_avg20"].replace(0, np.nan)

    out["st_line"], out["st_dir"] = supertrend(h, l, c, 10, 3.0)

    tenkan = (h.rolling(9).max() + l.rolling(9).min()) / 2
    kijun = (h.rolling(26).max() + l.rolling(26).min()) / 2
    out["ichi_tenkan"], out["ichi_kijun"] = tenkan, kijun
    # Cloud plotted 26 bars ahead, so the cloud at t was computed from bar t-26.
    out["ichi_span_a"] = ((tenkan + kijun) / 2).shift(26)
    out["ichi_span_b"] = ((h.rolling(52).max() + l.rolling(52).min()) / 2).shift(26)

    out["hh55_prev"] = h.rolling(55).max().shift(1)
    out["ll55_prev"] = l.rolling(55).min().shift(1)
    out["hh22"], out["ll22"] = h.rolling(22).max(), l.rolling(22).min()
    out["high52w"], out["low52w"] = h.rolling(252, min_periods=20).max(), l.rolling(252, min_periods=20).min()

    out["ret1"] = c.pct_change()
    out["ret5"] = c.pct_change(5)
    out["ret20"] = c.pct_change(20)
    out["ret63"] = c.pct_change(63)
    out["volatility20"] = out["ret1"].rolling(20).std()
    out["body"] = (c - o).abs()
    out["body_avg20"] = out["body"].rolling(20).mean()
    return out


def weekly_trend(df: pd.DataFrame) -> pd.DataFrame:
    """Weekly trend state mapped onto daily bars.

    A weekly bar is labelled with its Friday and only becomes visible to daily bars
    from that Friday's close onward, so no daily bar sees a week that has not closed.
    """
    wk = df.resample("W-FRI").agg({"Open": "first", "High": "max", "Low": "min", "Close": "last"}).dropna()
    wc = wk["Close"]
    w_ema = ema(wc, 20)
    w_macd = ema(wc, 12) - ema(wc, 26)
    w_hist = w_macd - ema(w_macd, 9)
    w_rsi = rsi(wc, 14)
    state = 0.5 * np.sign(wc - w_ema) + 0.5 * np.sign(w_hist)
    out = pd.DataFrame({"wk_trend": state, "wk_rsi": w_rsi, "wk_close": wc, "wk_ema20": w_ema}, index=wk.index)
    out = out[out.index <= df.index[-1]]  # drop the still-open week
    return out.reindex(df.index, method="ffill")
