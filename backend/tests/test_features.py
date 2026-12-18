"""Offline tests for the workflow features: delivery data, regime scoring, plan
simulation, events, filings, news log, journal, alerts, watchlist and portfolio."""
from datetime import date

import numpy as np
import pandas as pd
import pytest

from app import alerts, config, journal, portfolio, scanner, universe, userdata, watchlist
from app.analysis import plan_sim, regime, scoring, signals
from app.data import events, nse_delivery
from app.engine import build_frames
from app.news import filings
from app.news import log as news_log

from test_engine import make_prices


@pytest.fixture(autouse=True)
def tmp_userdata(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "USERDATA_DIR", tmp_path / "userdata")
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(config, "DESKTOP_NOTIFICATIONS", False)
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "")
    yield tmp_path


# ---------------------------------------------------------------- NSE delivery
MTO = """Security Wise Delivery Position - Compulsory Rolling Settlement
10,MTO,18122026,123,0001
Trade Date <18-DEC-2026>,Settlement Type <N>
Record Type,Sr No,Name of Security,Type,Quantity Traded,Deliverable Quantity,% of Deliverable Quantity
20,1,RELIANCE,EQ,1000,550,55.00
20,2,RELIANCE,BL,10,10,100.00
20,3,M&M,EQ,2000,800,40.00
20,4,BADROW,EQ,x,y,z
"""


def test_parse_mto_keeps_eq_series_only():
    assert nse_delivery.parse_mto(MTO) == {"RELIANCE": 55.0, "M&M": 40.0}


def test_delivery_cache_and_panel_roundtrip():
    nse_delivery._write_day(date(2026, 12, 17), {"TCS": 51.5, "INFY": 40.0})
    nse_delivery._write_day(date(2026, 12, 18), {"TCS": 60.0})
    nse_delivery._write_day(date(2026, 12, 16), None)   # holiday marker
    assert nse_delivery.load_day(date(2026, 12, 16)) == {}
    assert nse_delivery.load_day(date(2026, 12, 15)) is None
    assert nse_delivery.build_panel() == 2
    p = nse_delivery.panel_frame(["TCS", "INFY", "NOPE"])
    assert list(p.columns) == ["TCS", "INFY"]
    assert p.loc["2026-12-18", "TCS"] == 60.0 and np.isnan(p.loc["2026-12-18", "INFY"])
    nse_delivery.build_panel()   # rebuilding over a loaded panel must work (Windows file locks)


def test_delivery_signal_fires_on_spikes_without_lookahead():
    df = make_prices(n=300)
    ind_ret = df["Close"].pct_change()
    deliv = pd.Series(40.0 + np.random.default_rng(0).normal(0, 2, len(df)), index=df.index)
    deliv.iloc[200] = 80.0
    s = signals.delivery_signal(deliv, ind_ret)
    assert s.iloc[:15].isna().all()
    assert abs(s.iloc[200]) == 1.0 and np.sign(s.iloc[200]) == np.sign(ind_ret.iloc[200])
    cut = signals.delivery_signal(deliv.iloc[:150], ind_ret.iloc[:150])
    assert np.allclose(s.iloc[:150].fillna(-9), cut.fillna(-9))


def test_build_frames_adds_delivery_signal():
    df = make_prices(n=600)
    deliv = pd.Series(45.0, index=df.index) + np.random.default_rng(3).normal(0, 3, len(df))
    _, _, raw, _, _ = build_frames(df, make_prices(n=600, seed=9), deliv)
    assert "delivery_surge" in raw.columns
    _, _, raw2, _, _ = build_frames(df, make_prices(n=600, seed=9))
    assert "delivery_surge" not in raw2.columns


# ---------------------------------------------------------------- regime
def test_regime_labels():
    idx = pd.bdate_range("2020-01-01", periods=400)
    up = pd.DataFrame({"Close": np.linspace(100, 200, 400)}, index=idx)
    lab = regime.labels(up, idx)
    assert (lab.iloc[:199] == "").all() and lab.iloc[-1] == "bull"
    down = pd.DataFrame({"Close": np.linspace(200, 100, 400)}, index=idx)
    assert regime.labels(down, idx).iloc[-1] == "bear"
    cur = regime.current(up)
    assert cur["key"] == "bull" and cur["index_vs_200d"] > 0


def test_regime_shrink_moves_toward_global():
    g = {"sig": {"bull": {"edge": 0.02, "n": 5000}}}
    r = {"sig": {"bull": {"edge": 0.10, "n": 200}}}
    out = regime.shrink(r, g, horizon=10, kinds={"sig": "event"})
    assert out["sig"]["bull"]["edge"] == pytest.approx((200 * 0.10 + 200 * 0.02) / 400, abs=1e-5)
    out_state = regime.shrink(r, g, horizon=10, kinds={"sig": "state"})   # n_eff = 20
    assert out_state["sig"]["bull"]["edge"] == pytest.approx((20 * 0.10 + 200 * 0.02) / 220, abs=1e-5)


def test_contributions_use_regime_edges():
    idx = pd.bdate_range("2024-01-01", periods=4)
    active = pd.DataFrame({"sig": [1.0, 1.0, -1.0, 0.0]}, index=idx)
    rel = {"sig": {"bull": {"used_edge": 0.01}, "bear": {"used_edge": 0.02}}}
    lab = pd.Series(["bull", "bear", "bear", "bull"], index=idx)
    reg = {"bear": {"sig": {"bull": {"edge": -0.03}, "bear": {"edge": 0.05}}}}
    c = scoring.contributions(active, rel, lab, reg)["sig"].tolist()
    assert c == pytest.approx([0.01, -0.03, -0.05, 0.0])
    assert scoring.contributions(active, rel)["sig"].tolist() == pytest.approx([0.01, 0.01, -0.02, 0.0])


# ---------------------------------------------------------------- plan simulation
def _bars(rows):
    idx = pd.bdate_range("2024-01-01", periods=len(rows))
    df = pd.DataFrame(rows, columns=["Open", "High", "Low", "Close"], index=idx)
    df["atr"] = 2.0
    return df


def test_plan_sim_stop_target_gap_and_time():
    flat = [100, 101, 99, 100]
    # signal on bar 0 -> entry at bar 1 open (100); stop 1 ATR = 98; target 2R = 104
    df = _bars([flat, flat, [100, 105, 99.5, 104], flat, flat])
    pts = pd.Series([50, 0, 0, 0, 0], index=df.index, dtype=float)
    t = plan_sim.simulate(df, pts, 20, 1.0, 2.0, 10, 0.0)
    assert len(t) == 1 and t[0]["entry"] == 100 and t[0]["reason"] == "target" and t[0]["r"] == pytest.approx(2.0)

    df = _bars([flat, flat, [99, 100, 97, 97.5], flat])        # low breaks stop 98 -> exit at stop
    t = plan_sim.simulate(df, pd.Series([50, 0, 0, 0], index=df.index, dtype=float), 20, 1.0, 2.0, 10, 0.0)
    assert t[0]["reason"] == "stop" and t[0]["r"] == pytest.approx(-1.0)

    df = _bars([flat, flat, [95, 96, 94, 95], flat])           # gap below stop -> exit at the open
    t = plan_sim.simulate(df, pd.Series([50, 0, 0, 0], index=df.index, dtype=float), 20, 1.0, 2.0, 10, 0.0)
    assert t[0]["exit"] == 95 and t[0]["r"] == pytest.approx(-2.5)

    df = _bars([flat] * 8)                                     # nothing hit -> time exit after 3 bars
    t = plan_sim.simulate(df, pd.Series([50] + [0] * 7, index=df.index, dtype=float), 20, 1.0, 2.0, 3, 0.0)
    assert t[0]["reason"] == "time" and t[0]["bars"] == 3


def test_plan_sim_no_overlap_trailing_and_costs():
    rows = [[100 + i, 101 + i, 99.5 + i, 100.5 + i] for i in range(30)]
    df = _bars(rows)
    pts = pd.Series(50.0, index=df.index)                     # BUY every day
    t = plan_sim.simulate(df, pts, 20, 1.0, None, 5, 0.001)
    for a, b in zip(t, t[1:]):
        assert b["entry_idx"] > a["exit_idx"] - 1 and b["signal_idx"] >= a["exit_idx"]
    assert all(x["r"] < (x["exit"] - x["entry"]) / x["risk"] for x in t if x["reason"] != "open")
    st = plan_sim.stats(t, 1.0)
    assert st["trades"] == sum(1 for x in t if x["reason"] != "open")


def test_plan_replay_shape():
    df = indicators_frame()
    pts = pd.Series(np.where(np.arange(len(df)) % 40 == 0, 60.0, 0.0), index=df.index)
    rp = plan_sim.replay(df, pts, {"stop_mult": 2.0, "target_r": 2.0, "max_hold": 20}, 20, 0.001, 100)
    assert rp["trades"] > 0 and len(rp["recent"]) <= 8 and "rules" in rp


def indicators_frame():
    from app.analysis import indicators
    return indicators.compute(make_prices(n=500))


# ---------------------------------------------------------------- events
def test_events_guard(monkeypatch):
    monkeypatch.setattr(events, "next_results", lambda s: {"results_date": "2026-12-24", "source": "test"})
    g = events.guard("TCS.NS", 10, date(2026, 12, 18))
    assert g["business_days"] == 4 and g["within_horizon"]
    assert not events.guard("TCS.NS", 3, date(2026, 12, 18))["within_horizon"]
    assert events.guard("TCS.NS", 10, date(2027, 1, 5)) is None    # already past


# ---------------------------------------------------------------- filings
RSS = """<?xml version="1.0"?><rss><channel>
<item><title>Tata Consultancy Services Limited</title><link>https://nsearchives.nseindia.in/corporate/TCS_18122026150000_order.pdf</link>
<description>TCS has informed the Exchange about Bagging of order |SUBJECT: Bagging/Receiving of orders/contracts</description>
<pubDate>18-Dec-2026 15:00:00</pubDate></item>
<item><title>Infosys Limited</title><link>https://nsearchives.nseindia.in/corporate/xbrl/X_1.xml</link>
<description>Infosys has informed the Exchange about Closure of Trading Window |SUBJECT: Trading Window-XBRL</description>
<pubDate>18-Dec-2026 14:00:00</pubDate></item>
<item><title>Gangotri Textiles Limited</title><link>https://nsearchives.nseindia.in/corporate/xbrl/Y_2.xml</link>
<description>Gangotri Textiles Limited has informed the Exchange about CIRP |SUBJECT: Corporate Insolvency Resolution Process</description>
<pubDate>18-Dec-2026 13:00:00</pubDate></item>
</channel></rss>"""


def test_filings_parse_and_score():
    items = filings.parse_rss(RSS)
    assert [x["sym"] for x in items] == ["TCS", None]          # trading-window filing dropped
    assert items[1]["co"] == filings.norm_name("Gangotri Textiles Ltd")
    assert filings.score_filing(items[0]["subject"], items[0]["text"])[:2] == (0.5, "order / contract win")
    assert filings.score_filing(items[1]["subject"], items[1]["text"])[0] == -1.0
    assert filings.score_filing("Press Release", "Company reports record profit")[0] > 0


def test_filings_archive_matching(monkeypatch):
    items = filings.parse_rss(RSS)
    for x in items:
        x["ts"] = __import__("time").time()
    userdata.write_jsonl(filings.ARCHIVE, items)
    monkeypatch.setattr(filings, "refresh", lambda force=False: 0)
    filings._state.update(items=None, mtime=None)
    assert [x["sym"] for x in filings.for_stock("TCS.NS", "Tata Consultancy Services Limited")] == ["TCS"]
    assert len(filings.for_stock("GANGOTRI.NS", "Gangotri Textiles Limited")) == 1
    assert filings.for_stock("AAPL", "Apple Inc.") == []


# ---------------------------------------------------------------- news log
def test_news_log_edge_and_multiplier():
    idx = pd.bdate_range("2026-01-01", periods=300)
    close = pd.Series(np.linspace(100, 130, 300), index=idx)   # always rising
    rows = [{"date": idx[i].strftime("%Y-%m-%d"), "symbol": "X", "score": 0.5 if i % 2 else -0.5,
             "confidence": 0.3, "provider": "t", "price": 1.0} for i in range(0, 260)]
    userdata.write_jsonl(news_log.LOG, rows)
    res = news_log.evaluate(lambda s: pd.DataFrame({"Close": close}))
    assert res["n"] == 260 and res["edge"] == pytest.approx(0.0)   # base rate explains every "hit"
    assert news_log.multiplier() == 0.0
    userdata.write_jsonl(news_log.LOG, rows[:50])
    news_log.evaluate(lambda s: pd.DataFrame({"Close": close}))
    assert news_log.multiplier() == 1.0                              # too few samples: neutral weight


# ---------------------------------------------------------------- journal
def _result(sym="TCS.NS", action="BUY", as_of="2026-01-05", price=100.0):
    return {"symbol": sym, "name": sym, "horizon": {"key": "swing", "days": 10}, "as_of": as_of, "currency": "INR",
            "verdict": {"action": action, "score": 30.0, "confidence": 60.0},
            "price": {"last": price},
            "plan": {"long": {"entry": price, "stop_loss": price - 4, "targets": [{"price": price + 8}]},
                     "rules": {"max_hold": 20}},
            "regime": {"key": "bull"}}


def test_journal_record_dedupe_and_score():
    journal.record(_result(), "analyze")
    journal.record(_result(), "scan")
    journal.record(_result(sym="INFY.NS", action="SELL"), "scan")
    assert len(journal.entries()) == 2
    assert {e["source"] for e in journal.entries()} == {"analyze+scan", "scan"}
    idx = pd.bdate_range("2026-01-01", periods=40)
    df = pd.DataFrame({"Open": 101.0, "High": 102.0, "Low": 100.0, "Close": 101.0}, index=idx)
    df.iloc[10:, :] = [109.0, 110.0, 108.5, 110.0]       # jumps through the target
    res = journal.score_pending(lambda s: df)
    assert res["scored"] == 2 and res["pending"] == 0
    rows = {e["symbol"]: e for e in journal.entries()}
    assert rows["TCS.NS"]["hit"] is True and rows["TCS.NS"]["plan_exit"] == "target"
    assert rows["INFY.NS"]["hit"] is False and "plan_r" not in rows["INFY.NS"]
    st = journal.stats()
    assert st["scored"] == 2 and next(a for a in st["by_action"] if a["action"] == "BUY")["plan_trades"] == 1
    journal.record(_result(), "analyze")                 # re-recording must not un-score
    assert journal.entries(symbol="TCS.NS")[0]["status"] == "scored"


# ---------------------------------------------------------------- alerts
def _row(sym, price, action="HOLD", as_of="2026-12-18", **kw):
    return {"symbol": sym, "name": sym, "price": price, "action": action, "score": 10.0, "as_of": as_of,
            "buy_trigger": {"price": 105.0}, "sell_trigger": {"price": 95.0}, "trailing": 97.0,
            "vol_ratio": 1.5, "confidence_label": "High", **kw}


def test_alert_rules():
    prev = {"A.NS": {**_row("A.NS", 104, as_of="2026-12-17")},
            "B.NS": {**_row("B.NS", 98, as_of="2026-12-17")},
            "C.NS": {**_row("C.NS", 100, action="BUY", as_of="2026-12-17")},
            "N.NS": {**_row("N.NS", 100, as_of="2026-12-17")}}
    rows = [_row("A.NS", 106), _row("B.NS", 94), _row("C.NS", 101, action="HOLD"),
            _row("N.NS", 101, action="STRONG BUY"), _row("NEW.NS", 101, action="STRONG BUY")]
    found = alerts.evaluate(rows, prev, held={"B.NS"}, watched={"A.NS", "C.NS"})
    kinds = {(a["symbol"], a["kind"]) for a in found}
    assert ("A.NS", "buy_trigger") in kinds
    assert ("B.NS", "sell_trigger") in kinds and ("B.NS", "trailing_stop") in kinds
    assert ("C.NS", "verdict") in kinds
    assert ("N.NS", "strong_buy") in kinds and ("NEW.NS", "strong_buy") not in kinds
    assert not alerts.evaluate(rows, {r["symbol"]: dict(r) for r in rows}, {"B.NS"}, {"A.NS"})  # same bar


def test_alerts_run_persists_state_and_log():
    out = alerts.run([_row("A.NS", 100)], set(), {"A.NS"}, send=False)
    assert out["alerts"] == []
    out = alerts.run([_row("A.NS", 106, as_of="2026-12-19")], set(), {"A.NS"}, send=False)
    assert [a["kind"] for a in out["alerts"]] == ["buy_trigger"]
    assert len(alerts.recent()) == 1
    assert "A.NS" in alerts.summary_text(out["alerts"]) or "A:" in alerts.summary_text(out["alerts"])


# ---------------------------------------------------------------- watchlist, portfolio, universe, scanner
def test_watchlist_and_manual_portfolio(monkeypatch):
    watchlist.add("tcs.ns", "TCS")
    watchlist.add("TCS.NS")
    assert [w["symbol"] for w in watchlist.items()] == ["TCS.NS"] and watchlist.contains("tcs.ns")
    watchlist.remove("TCS.NS")
    assert watchlist.items() == []
    monkeypatch.setattr(portfolio.angel_one, "available", lambda: False)
    portfolio.add_manual("infy.ns", 10, 1500)
    portfolio.add_manual("INFY.NS", 20, 1400)          # replaces the manual row
    h = portfolio.holdings()
    assert h["angel"]["configured"] is False and len(h["items"]) == 1 and h["items"][0]["qty"] == 20
    assert portfolio.position("INFY.NS")["avg_price"] == 1400
    with pytest.raises(ValueError):
        portfolio.add_manual("X", 0, 10)
    assert [x["symbol"] for x in universe.symbols_for("holdings")] == ["INFY.NS"]


def test_index_members_from_snapshot(monkeypatch):
    def offline(*a, **k):
        raise OSError("offline")
    monkeypatch.setattr(universe.requests, "get", offline)
    n50 = universe.index_members("nifty50")
    assert len(n50) == 50 and all(x["symbol"].endswith(".NS") for x in n50)
    assert len(universe.index_members("nifty200")) == 200


def test_scanner_row_from():
    r = _result()
    r["price"].update(change_pct=0.01, vol_ratio=1.2)
    r["verdict"].update(confidence_label="Medium", warnings=["x"])
    r["plan"]["long"].update(entry_zone=[98.0, 100.0])
    r["plan"].update(triggers={"buy": {"price": 105.0, "text": ""}, "sell": {"price": 95.0, "text": ""}},
                     trailing_stop={"long": 97.0, "short": 103.0})
    r.update(events={"results_date": "2027-01-10", "within_horizon": False}, delivery={"last_pct": 55.0},
             news={"available": True, "label": "bullish"}, data_source={"provider": "yahoo"})
    row = scanner.row_from(r)
    assert row["t1"] == 108.0 and row["delivery_pct"] == 55.0 and row["news"] == "bullish" and row["warnings"] == 1
