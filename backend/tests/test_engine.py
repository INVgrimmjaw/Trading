"""Offline tests on synthetic prices (no network)."""
import numpy as np
import pandas as pd
import pytest

from app.analysis import candlesticks, indicators, scoring, trade_plan
from app.analysis.backtest import forward_returns, signal_reliability
from app.engine import build_frames


def make_prices(n=700, seed=1, drift=0.0003, vol=0.015, start="2021-01-04"):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(start, periods=n)
    close = 100 * np.exp(np.cumsum(rng.normal(drift, vol, n)))
    open_ = close * np.exp(rng.normal(0, vol / 3, n))
    high = np.maximum(open_, close) * np.exp(np.abs(rng.normal(0, vol / 2, n)))
    low = np.minimum(open_, close) * np.exp(-np.abs(rng.normal(0, vol / 2, n)))
    volume = rng.integers(1_000_000, 5_000_000, n).astype(float)
    return pd.DataFrame({"Open": open_, "High": high, "Low": low, "Close": close, "Volume": volume}, index=idx)


@pytest.mark.parametrize("seed", [1, 7])
def test_signals_have_no_lookahead(seed):
    """Every signal at bar t must be identical whether or not later bars exist."""
    df = make_prices(seed=seed)
    bench = make_prices(seed=seed + 100)
    cut = 520
    _, _, raw_full, act_full, _ = build_frames(df, bench)
    _, _, raw_cut, act_cut, _ = build_frames(df.iloc[:cut], bench)
    a = raw_full.iloc[:cut].fillna(-99)
    b = raw_cut.fillna(-99)
    mismatched = [c for c in a.columns if not np.allclose(a[c].to_numpy(), b[c].to_numpy(), atol=1e-9)]
    assert not mismatched, f"look-ahead in: {mismatched}"
    assert np.allclose(act_full.iloc[:cut].fillna(-99), act_cut.fillna(-99), atol=1e-9)


def test_indicator_ranges():
    ind = indicators.compute(make_prices())
    rsi = ind["rsi"].dropna()
    assert ((rsi >= 0) & (rsi <= 100)).all()
    assert (ind["atr"].dropna() > 0).all()
    assert set(ind["st_dir"].unique()) <= {-1.0, 0.0, 1.0}
    stoch = ind["stoch_k"].dropna()
    assert ((stoch >= 0) & (stoch <= 100)).all()


def test_bullish_engulfing_after_decline():
    idx = pd.bdate_range("2024-01-01", periods=30)
    closes = list(np.linspace(120, 100, 28))
    rows = []
    for c in closes:
        rows.append((c + 0.6, c + 0.9, c - 0.3, c))  # small red candles in a decline
    rows.append((100.2, 100.4, 98.9, 99.0))           # red bar
    rows.append((98.8, 101.6, 98.6, 101.4))           # green bar engulfing it
    df = pd.DataFrame(rows, columns=["Open", "High", "Low", "Close"], index=idx)
    df["Volume"] = 1e6
    out = candlesticks.detect(df)
    assert out["cdl_engulfing"].iloc[-1] == 1.0


def test_score_mapping_is_monotonic_and_hits_thresholds():
    knots = [-0.1, -0.04, -0.015, 0.0, 0.015, 0.04, 0.1]
    raw = pd.Series(np.linspace(-0.2, 0.2, 101))
    pts = scoring.to_points(raw, knots)
    assert (np.diff(pts.to_numpy()) >= 0).all()
    assert pts.min() == -100 and pts.max() == 100
    assert scoring.to_points(pd.Series([0.015]), knots).iloc[0] == pytest.approx(20)
    assert scoring.verdict(20, 20, 45) == "BUY"
    assert scoring.verdict(-50, 20, 45) == "STRONG SELL"
    assert scoring.verdict(5, 20, 45) == "HOLD"


def test_reliability_uses_prior_edge_when_given():
    df = make_prices()
    _, _, raw, _, warmup = build_frames(df, None)
    fwd = forward_returns(df["Close"], 10)
    prior = {"trend_sma200": {"bull": {"edge": -0.02, "n": 1000, "hit_rate": 0.5},
                              "bear": {"edge": 0.03, "n": 900, "hit_rate": 0.45}}}
    rel = signal_reliability(raw, fwd, 10, start=warmup, prior=prior)
    assert rel["trend_sma200"]["bull"]["used_edge"] == pytest.approx(-0.02)
    assert rel["trend_sma200"]["bear"]["used_edge"] == pytest.approx(0.03)
    rel0 = signal_reliability(raw, fwd, 10, start=warmup)
    e = rel0["trend_sma200"]["bull"]
    if e["n"]:
        assert abs(e["used_edge"]) <= abs(e["edge"]) + 1e-12  # shrunk toward zero


@pytest.mark.parametrize("action", ["BUY", "SELL", "HOLD"])
def test_trade_plan_geometry(action):
    df = make_prices(seed=3)
    ind, structure, _, _, _ = build_frames(df, None)
    hz = {"days": 10, "label": "Swing", "atr_mult": 2.0}
    plan = trade_plan.build(ind, structure, action, hz, False, False)
    lg, sh = plan["long"], plan["short"]
    assert lg["stop_loss"] < lg["entry_zone"][0] <= lg["entry"] <= lg["entry_zone"][1]
    assert all(t["price"] > lg["entry"] for t in lg["targets"])
    assert [t["price"] for t in lg["targets"]] == sorted(t["price"] for t in lg["targets"])
    assert sh["stop_loss"] > sh["entry_zone"][1] >= sh["entry"] >= sh["entry_zone"][0]
    assert all(t["price"] < sh["entry"] for t in sh["targets"])
    price = float(ind["Close"].iloc[-1])
    assert lg["entry_zone"][1] <= price + 1e-9  # never chase above the current price
