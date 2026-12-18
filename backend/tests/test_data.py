"""Offline tests for the market-data layer: Angel One client, split adjustment,
cross-check and Yahoo fallback. HTTP calls and Yahoo are faked; no network."""
import base64
import json
import os
from datetime import date

import numpy as np
import pandas as pd
import pytest

from app import config
from app.data import angel_one, market_data


def bars(n=300, start="2024-01-01", seed=3, price=500.0):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(start, periods=n)
    close = price * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    open_ = close * np.exp(rng.normal(0, 0.003, n))
    return pd.DataFrame({"Open": open_, "High": np.maximum(open_, close) * 1.005,
                         "Low": np.minimum(open_, close) * 0.995, "Close": close,
                         "Volume": np.full(n, 1_000_000.0)}, index=idx)


def unadjusted(adj, at, ratio):
    """What a raw exchange feed shows: before the ex-date prices are `ratio` times higher."""
    raw = adj.copy()
    raw.iloc[:at, :4] *= ratio
    raw.iloc[:at, 4] /= ratio
    return raw


class FakeResp:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code, self._payload, self.text = status, payload, text

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


@pytest.fixture
def creds(monkeypatch):
    for k, v in {"ANGEL_API_KEY": "key", "ANGEL_CLIENT_CODE": "C1", "ANGEL_MPIN": "1234",
                 "ANGEL_TOTP_SECRET": "JBSWY3DPEHPK3PXP", "MARKET_DATA_PROVIDER": "auto"}.items():
        monkeypatch.setattr(config, k, v)
    monkeypatch.setattr(angel_one, "_state", angel_one._State())
    monkeypatch.setattr(angel_one, "MIN_REQUEST_GAP", 0.0)
    market_data._cache.clear()
    yield
    market_data._cache.clear()


# ---- TOTP -------------------------------------------------------------------
def test_totp_matches_rfc6238_vectors():
    secret = base64.b32encode(b"12345678901234567890").decode()
    assert angel_one.totp(secret, 59, digits=8) == "94287082"
    assert angel_one.totp(secret, 1111111109, digits=8) == "07081804"
    assert angel_one.totp(secret, 1234567890, digits=8) == "89005924"
    spaced = " ".join([secret.lower()[:8], secret.lower()[8:]])   # as some sites display it
    assert angel_one.totp(spaced, 59) == "287082"


# ---- Split / bonus adjustment -------------------------------------------------
adjust = market_data.adjust_raw_prices
NO_SPLITS = pd.Series(dtype=float)


def test_split_applied_when_data_is_raw():
    adj = bars()
    raw = unadjusted(adj, 150, 2.0)
    out, ev = adjust(raw, adj, pd.Series([2.0], index=[adj.index[150]]))
    assert ev == [{"date": str(adj.index[150].date()), "ratio": 2.0, "applied": True, "listed_ratio": 2.0}]
    np.testing.assert_allclose(out.to_numpy(), adj.to_numpy(), rtol=1e-12)


def test_split_skipped_when_data_already_adjusted():
    adj = bars()
    out, ev = adjust(adj, adj, pd.Series([2.0], index=[adj.index[150]]))
    assert len(ev) == 1 and ev[0]["applied"] is False
    pd.testing.assert_frame_equal(out, adj)


def test_wrong_listed_ratio_uses_measured_shift():
    """Bajaj Finance 2025: Yahoo lists 2.0, the real factor is 10 (4:1 bonus + 1:2 split).
    The reference also carries small price differences and a 2% dividend adjustment."""
    adj = bars()
    rng = np.random.default_rng(9)
    ref = adj.mul(np.exp(rng.normal(0, 0.001, len(adj))), axis=0)
    ref.iloc[:80, :4] *= 0.98
    raw = unadjusted(adj, 150, 10.0)
    out, ev = adjust(raw, ref, pd.Series([2.0], index=[adj.index[150]]))
    assert len(ev) == 1 and ev[0]["applied"] and ev[0]["ratio"] == pytest.approx(10, rel=0.01)
    np.testing.assert_allclose(out["Close"].to_numpy(), adj["Close"].to_numpy(), rtol=0.01)


def test_unlisted_split_found_from_reference():
    adj = bars()
    out, ev = adjust(unadjusted(adj, 100, 2.0), adj, NO_SPLITS)
    assert [(e["applied"], e["listed_ratio"]) for e in ev] == [(True, None)]
    np.testing.assert_allclose(out.to_numpy(), adj.to_numpy(), rtol=1e-9)


def test_split_dated_a_day_off_and_two_events():
    adj = bars()
    raw = unadjusted(unadjusted(adj, 150, 3.0), 60, 2.0)   # 1:1 bonus at bar 60, 1:3 split at bar 150
    splits = pd.Series([2.0, 3.0], index=[adj.index[60], adj.index[149]])   # second one dated a day early
    out, ev = adjust(raw, adj, splits)
    assert [e["applied"] for e in ev] == [True, True]
    assert ev[1]["date"] == str(adj.index[150].date())
    np.testing.assert_allclose(out.to_numpy(), adj.to_numpy(), rtol=1e-12)


def test_listed_split_applied_without_reference():
    adj = bars()
    out, ev = adjust(unadjusted(adj, 150, 2.0), None, pd.Series([2.0], index=[adj.index[150]]))
    assert ev[0]["applied"]
    np.testing.assert_allclose(out.to_numpy(), adj.to_numpy(), rtol=1e-12)


def test_reference_jump_does_not_distort_clean_raw():
    """If Yahoo failed to adjust and the raw series is smooth, leave the raw series alone."""
    adj = bars()
    out, ev = adjust(adj, unadjusted(adj, 100, 2.0), NO_SPLITS)
    assert ev == []
    pd.testing.assert_frame_equal(out, adj)


def test_demerger_in_both_sources_is_flagged_not_adjusted():
    """Tata Motors Oct 2025: neither source adjusts, so the gap stays and is reported."""
    raw = unadjusted(bars(), 250, 1 / 0.6)
    out, ev = adjust(raw, raw.copy(), NO_SPLITS)
    assert ev == []
    w = market_data.gap_warnings(out)
    assert len(w) == 1 and "gapped -4" in w[0]


def test_gap_warning_flags_unexplained_drop():
    raw = unadjusted(bars(), 250, 2.0)
    w = market_data.gap_warnings(raw)
    assert len(w) == 1 and "-50%" in w[0]
    assert market_data.gap_warnings(bars()) == []


def test_cross_check_uses_last_common_close():
    a = bars()
    ok = market_data.cross_check(a, a.copy(), tolerance=0.01)
    assert ok["ok"] and ok["diff_pct"] == 0 and ok["date"] == str(a.index[-1].date())
    b = a.copy()
    b.iloc[-1, 3] *= 1.02
    bad = market_data.cross_check(a, b, tolerance=0.01)
    assert not bad["ok"] and bad["diff_pct"] == pytest.approx(1 / 1.02 - 1)


# ---- Instrument lookup ------------------------------------------------------
def test_compact_keeps_only_nse_bse_cash_and_indices():
    rows = [
        {"token": "2885", "symbol": "RELIANCE-EQ", "name": "RELIANCE", "instrumenttype": "", "exch_seg": "NSE"},
        {"token": "1", "symbol": "RELIANCE26DECFUT", "name": "RELIANCE", "instrumenttype": "FUTSTK", "exch_seg": "NFO"},
        {"token": "99926000", "symbol": "Nifty 50", "name": "NIFTY", "instrumenttype": "AMXIDX", "exch_seg": "NSE"},
    ]
    assert [r[1] for r in angel_one._compact(rows)] == ["2885", "99926000"]


def test_lookup_maps_yahoo_symbols():
    ins = angel_one._index([
        ["NSE", "2885", "RELIANCE-EQ", "RELIANCE", ""], ["NSE", "2031", "M&M-EQ", "M&M", ""],
        ["NSE", "9999", "FOO-BE", "FOO", ""], ["BSE", "500325", "RELIANCE", "RELIANCE", ""],
        ["NSE", "99926000", "Nifty 50", "NIFTY", "AMXIDX"], ["BSE", "99919000", "SENSEX", "SENSEX", "AMXIDX"],
    ])
    lk = angel_one.lookup
    assert lk("RELIANCE.NS", ins) == ("NSE", "2885", "RELIANCE-EQ")
    assert lk("m&m.ns", ins) == ("NSE", "2031", "M&M-EQ")
    assert lk("FOO.NS", ins) == ("NSE", "9999", "FOO-BE")
    assert lk("RELIANCE.BO", ins) == ("BSE", "500325", "RELIANCE")
    assert lk("500325.BO", ins) == ("BSE", "500325", "RELIANCE")
    assert lk("^NSEI", ins) == ("NSE", "99926000", "NIFTY 50")
    assert lk("^BSESN", ins) == ("BSE", "99919000", "SENSEX")
    assert lk("NOPE.NS", ins) is None
    assert lk("AAPL", ins) is None


# ---- HTTP client --------------------------------------------------------------
def test_post_reads_both_error_formats(monkeypatch):
    def run(resp):
        monkeypatch.setattr(angel_one.requests, "post", lambda *a, **k: resp)
        with pytest.raises(angel_one.AngelError) as e:
            angel_one._post("/x", {})
        return e.value.code

    assert run(FakeResp(200, {"success": False, "message": "Invalid Token", "errorCode": "AG8001", "data": ""})) == "AG8001"
    assert run(FakeResp(200, {"status": False, "message": "Too many requests", "errorcode": "AB1021"})) == "AB1021"
    assert run(FakeResp(403, None, "Access denied because of exceeding access rate")) == "AB1021"


def test_expired_token_triggers_one_relogin(creds, monkeypatch):
    calls = []

    def post(url, data=None, headers=None, timeout=None):
        body = json.loads(data)
        route = url.rsplit("/", 1)[-1]
        calls.append(route)
        if route == "loginByPassword":
            assert body["clientcode"] == "C1" and body["password"] == "1234" and len(body["totp"]) == 6
            assert "Authorization" not in headers
            return FakeResp(200, {"status": True, "data": {"jwtToken": f"Bearer T{calls.count(route)}"}})
        if headers["Authorization"] == "Bearer T1":
            return FakeResp(200, {"success": False, "message": "Token Expired", "errorCode": "AG8002"})
        return FakeResp(200, {"status": True, "data": [["2026-12-17T00:00:00+05:30", 1, 2, 0.5, 1.5, 100]]})

    monkeypatch.setattr(angel_one.requests, "post", post)
    data = angel_one._call(angel_one.CANDLE_PATH, {"x": 1})
    assert data["data"][0][4] == 1.5
    assert calls == ["loginByPassword", "getCandleData", "loginByPassword", "getCandleData"]


def test_failed_login_is_not_retried_during_cooldown(creds, monkeypatch):
    calls = []

    def post(url, data=None, headers=None, timeout=None):
        calls.append(url)
        return FakeResp(200, {"status": False, "message": "Invalid MPIN", "errorcode": "AB1050"})

    monkeypatch.setattr(angel_one.requests, "post", post)
    for _ in range(2):
        with pytest.raises(angel_one.AngelError):
            angel_one._call(angel_one.CANDLE_PATH, {})
    assert len(calls) == 1
    assert "Invalid MPIN" in angel_one.status()["last_error"]


def test_daily_history_chunks_and_stops_at_listing(monkeypatch):
    listing = date(2023, 3, 1)
    seen = []

    def fake(exchange, token, start, end):
        seen.append((start, end))
        days = pd.bdate_range(max(start, listing), end) if end >= listing else []
        return [[f"{d:%Y-%m-%d}T00:00:00+05:30", 10, 11, 9, 10.5, 1000] for d in days]

    monkeypatch.setattr(angel_one, "_candles", fake)
    df = angel_one.daily_history("NSE", "1", date(2015, 1, 1), date(2026, 12, 17))
    assert all((e - s).days < angel_one.CHUNK_DAYS for s, e in seen)
    assert seen[-1][1] < listing and len(seen) == 3          # one empty chunk, then stop
    assert df.index.min() == pd.Timestamp(listing) and df.index.max() == pd.Timestamp("2026-12-17")
    assert df.index.is_monotonic_increasing and df.index.is_unique
    assert list(df.columns) == ["Open", "High", "Low", "Close", "Volume"]


# ---- get_history / resolve ----------------------------------------------------
def test_get_history_angel_path(creds, monkeypatch):
    adj = bars(start="2025-01-01")
    raw = unadjusted(adj, 200, 2.0)
    splits = pd.Series([2.0], index=[adj.index[200]])
    monkeypatch.setattr(angel_one, "lookup", lambda s, ins=None: ("NSE", "2885", "TEST-EQ"))
    monkeypatch.setattr(angel_one, "daily_history", lambda e, t, s, end=None: raw.copy())
    monkeypatch.setattr(market_data, "_yahoo_frame",
                        lambda sym, p, s: (adj.copy(), splits, {"currency": "INR", "longName": "Test Ltd"}))
    df, meta = market_data.get_history("TEST.NS")
    ds = meta["data_source"]
    assert ds["provider"] == "angel" and ds["label"] == "Angel One SmartAPI (NSE)"
    assert ds["splits"][0]["applied"] and ds["cross_check"]["ok"] and ds["warnings"] == []
    assert meta["longName"] == "Test Ltd"
    np.testing.assert_allclose(df["Close"].to_numpy(), adj["Close"].to_numpy())


def test_get_history_falls_back_to_yahoo(creds, monkeypatch):
    def boom(*a, **k):
        raise angel_one.AngelError("Angel One login failed: Invalid MPIN", "LOGIN")

    monkeypatch.setattr(angel_one, "lookup", lambda s, ins=None: ("NSE", "1", "X-EQ"))
    monkeypatch.setattr(angel_one, "daily_history", boom)
    monkeypatch.setattr(market_data, "_yahoo_frame", lambda sym, p, s: (bars(), pd.Series(dtype=float), {}))
    df, meta = market_data.get_history("TEST2.NS")
    ds = meta["data_source"]
    assert ds["provider"] == "yahoo" and "Invalid MPIN" in ds["fallback_reason"]
    assert ds["warnings"][0].startswith("Angel One data unavailable")
    assert len(df) == 300


def test_provider_selection(creds, monkeypatch):
    assert market_data._use_angel("TCS.NS") and market_data._use_angel("^NSEI")
    assert not market_data._use_angel("AAPL")
    monkeypatch.setattr(config, "MARKET_DATA_PROVIDER", "yahoo")
    assert not market_data._use_angel("TCS.NS")
    monkeypatch.setattr(config, "MARKET_DATA_PROVIDER", "auto")
    monkeypatch.setattr(config, "ANGEL_TOTP_SECRET", "")
    assert not market_data._use_angel("TCS.NS")


def test_resolve_uses_angel_symbol_when_search_is_down(creds, monkeypatch):
    def down(q, limit=8):
        raise ConnectionError("search down")

    monkeypatch.setattr(market_data, "search", down)
    monkeypatch.setattr(angel_one, "lookup",
                        lambda s, ins=None: ("NSE", "3456", "TMPV-EQ") if s == "TMPV.NS" else None)
    assert market_data.resolve("tmpv")["symbol"] == "TMPV.NS"
    assert market_data.resolve("TCS.NS")["symbol"] == "TCS.NS"
    with pytest.raises(market_data.TickerNotFound, match="unavailable"):
        market_data.resolve("Tata Motors Passenger")


def test_env_file_loader(tmp_path, monkeypatch):
    p = tmp_path / ".env"
    p.write_text('# comment\nZZ_A=1\nZZ_B = "two words"\nZZ_C=file\n\nnot a pair\n', encoding="utf-8")
    monkeypatch.setenv("ZZ_C", "from-env")
    try:
        config._load_env_file(p)
        assert os.environ["ZZ_A"] == "1" and os.environ["ZZ_B"] == "two words"
        assert os.environ["ZZ_C"] == "from-env"     # real environment wins
    finally:
        os.environ.pop("ZZ_A", None)
        os.environ.pop("ZZ_B", None)
