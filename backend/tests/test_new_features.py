"""Offline tests for the second feature set: insider trades, fundamentals, momentum
ranking, paper trading, Telegram commands, the LLM news reader (Groq and Claude
clients) and Angel One
stop-loss orders. Nothing here touches the network or places an order."""
import json
import time

import numpy as np
import pandas as pd
import pytest
import requests

from app import config, paper, ranking, telegram_bot, userdata
from app.data import angel_one, angel_orders, fundamentals
from app.news import claude_client, groq_client, insider, llm_client, llm_provider


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "USERDATA_DIR", tmp_path / "userdata")
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(config, "DESKTOP_NOTIFICATIONS", False)
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setattr(fundamentals, "CACHE_FILE", tmp_path / "cache" / "fundamentals.json")
    monkeypatch.setattr(fundamentals, "_mem", {"data": None})
    monkeypatch.setattr(llm_provider, "CACHE_FILE", tmp_path / "cache" / "llm_news_scores.json")
    monkeypatch.setattr(llm_provider, "_cache", {"data": None})
    monkeypatch.setattr(insider, "refresh", lambda force=False: 0)
    monkeypatch.setattr(insider, "_state", {"fetched": 0.0, "items": None, "mtime": None})
    monkeypatch.setattr(angel_orders, "_previews", {})
    monkeypatch.setattr(config, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(config, "LLM_MODEL", "")
    monkeypatch.setattr(groq_client, "_state", {"blocked_until": 0.0})
    yield tmp_path


def ohlc(close, start="2025-01-01"):
    close = np.asarray(close, dtype=float)
    idx = pd.bdate_range(start, periods=len(close))
    o = np.r_[close[0], close[:-1]]
    return pd.DataFrame({"Open": o, "High": np.maximum(o, close) * 1.004, "Low": np.minimum(o, close) * 0.996,
                         "Close": close, "Volume": 1e6}, index=idx)


# ---------------------------------------------------------------- insider trades
RSS = """<?xml version="1.0"?><rss><channel>
<item><title>ABC</title><link>https://nsearchives.nseindia.com/corporate/xbrl/IT_1.xml</link>
<description>ABC|ABC Industries Limited|Original|Regulation 7 (2)|xml|html</description>
<pubDate>17-Dec-2026 18:30:00</pubDate></item>
<item><title>bad</title><link>https://nsearchives.nseindia.com/corporate/xbrl/IT_2.xml</link><description>|x</description></item>
</channel></rss>"""

XBRL = """<?xml version="1.0"?>
<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:p="http://example.com/pit">
 <p:Symbol contextRef="OneD">ABC</p:Symbol>
 <p:NameOfTheCompany contextRef="OneD">ABC Industries Limited</p:NameOfTheCompany>
 <p:DateOfFiling contextRef="OneD">2026-12-17</p:DateOfFiling>
 <p:CategoryOfPerson contextRef="D1">Promoter Group</p:CategoryOfPerson>
 <p:NameOfThePerson contextRef="D1">A Promoter</p:NameOfThePerson>
 <p:SecuritiesAcquiredOrDisposedTransactionType contextRef="D1">Buy</p:SecuritiesAcquiredOrDisposedTransactionType>
 <p:ModeOfAcquisitionOrDisposal contextRef="D1">Market Purchase</p:ModeOfAcquisitionOrDisposal>
 <p:SecuritiesAcquiredOrDisposedNumberOfSecurity contextRef="D1">10,000</p:SecuritiesAcquiredOrDisposedNumberOfSecurity>
 <p:SecuritiesAcquiredOrDisposedValueOfSecurity contextRef="D1">25000000</p:SecuritiesAcquiredOrDisposedValueOfSecurity>
 <p:DateOfAllotmentAdviceOrAcquisitionOfSharesOrSaleOfSharesSpecifyToDate contextRef="D1">2026-12-16</p:DateOfAllotmentAdviceOrAcquisitionOfSharesOrSaleOfSharesSpecifyToDate>
 <p:CategoryOfPerson contextRef="D2">Director</p:CategoryOfPerson>
 <p:NameOfThePerson contextRef="D2">B Director</p:NameOfThePerson>
 <p:SecuritiesAcquiredOrDisposedTransactionType contextRef="D2">Sell</p:SecuritiesAcquiredOrDisposedTransactionType>
 <p:ModeOfAcquisitionOrDisposal contextRef="D2">Market Sale</p:ModeOfAcquisitionOrDisposal>
 <p:SecuritiesAcquiredOrDisposedNumberOfSecurity contextRef="D2">2000</p:SecuritiesAcquiredOrDisposedNumberOfSecurity>
 <p:SecuritiesAcquiredOrDisposedValueOfSecurity contextRef="D2">5000000</p:SecuritiesAcquiredOrDisposedValueOfSecurity>
 <p:CategoryOfPerson contextRef="D3">Designated Person</p:CategoryOfPerson>
 <p:SecuritiesAcquiredOrDisposedTransactionType contextRef="D3">Sell</p:SecuritiesAcquiredOrDisposedTransactionType>
 <p:ModeOfAcquisitionOrDisposal contextRef="D3">Off Market</p:ModeOfAcquisitionOrDisposal>
</xbrli:xbrl>"""


def test_insider_rss_and_xbrl_parsing():
    feed = insider.parse_rss(RSS)
    assert [f["symbol"] for f in feed] == ["ABC"] and feed[0]["ts"] and not feed[0]["revised"]
    rows = insider.parse_xbrl(XBRL)
    assert len(rows) == 3
    d1 = next(r for r in rows if r["person"] == "A Promoter")
    assert d1["symbol"] == "ABC" and d1["qty"] == 10000 and d1["value"] == 25e6 and d1["date"] == "2026-12-16"


@pytest.mark.parametrize("row,expected", [
    ({"category": "Promoter", "txn": "Buy", "mode": "Market Purchase"}, 0.6),
    ({"category": "Director", "txn": "Sell", "mode": "Market Sale"}, -0.24),
    ({"category": "Designated Person", "txn": "Sell", "mode": "Off Market"}, 0.0),
    ({"category": "Employee", "txn": "Buy", "mode": "ESOP"}, 0.0),
    ({"category": "Promoter", "txn": "Pledge Creation", "mode": "Pledge"}, -0.3),
    ({"category": "Promoter", "txn": "Invocation of pledge", "mode": "Invocation"}, -0.6),
    ({"category": "Promoter", "txn": "Revocation of pledge", "mode": "Revoke"}, 0.2),
])
def test_insider_trade_scores(row, expected):
    assert insider.score_trade(row)[0] == pytest.approx(expected)


def test_insider_summary_and_news_items():
    rows = insider.parse_xbrl(XBRL)
    link = "https://nsearchives.nseindia.com/corporate/xbrl/IT_1.xml"
    for r in rows:
        r.update(link=link, ts=time.time() - 3600)
    userdata.write_jsonl(insider.ARCHIVE, rows)
    s = insider.summary("ABC.NS")
    assert s["label"] == "buying" and s["insider_buy_value"] == 25e6 and s["insider_sell_value"] == 5e6
    assert (s["buyers"], s["sellers"], s["filings"]) == (1, 1, 1)
    assert insider.summary("ABC.BO") is None and insider.summary("XYZ.NS") is None
    news = insider.as_news("ABC.NS")
    assert len(news) == 1 and news[0]["sentiment"] == pytest.approx(0.36) and news[0]["material"]
    assert "Promoter" in news[0]["title"] and news[0]["kind"] == "insider"


# ---------------------------------------------------------------- fundamentals
def test_fundamentals_flags():
    weak = fundamentals.assess({"ttm_net_income": -5e8, "debt_to_equity": 250, "sector": "Industrials"})
    assert weak["quality"] == "weak" and {f["key"] for f in weak["flags"]} == {"losses", "high_debt"}
    bank = fundamentals.assess({"debt_to_equity": 600, "sector": "Financial Services", "roe": 0.16,
                                "earnings_growth": 0.05, "revenue_growth": 0.08})
    assert bank["quality"] == "strong" and [f["level"] for f in bank["flags"]] == ["green"]
    pricey = fundamentals.assess({"pe": 95, "roe": 0.2, "earnings_growth": 0.1, "revenue_growth": 0.1})
    assert pricey["quality"] == "ok"
    slipping = fundamentals.assess({"earnings_growth": -0.15, "revenue_growth": -0.12})
    assert slipping["quality"] == "ok" and all(f["level"] == "amber" for f in slipping["flags"])


def test_fundamentals_cache(monkeypatch):
    calls = []

    def fetch(sym):
        calls.append(sym)
        return {"pe": 20.0, "roe": 0.2, "earnings_growth": 0.1, "revenue_growth": 0.1, "sector": "Technology"}

    monkeypatch.setattr(fundamentals, "fetch", fetch)
    a = fundamentals.get("TCS.NS")
    b = fundamentals.get("TCS.NS")
    assert a["quality"] == b["quality"] == "strong" and calls == ["TCS.NS"]
    assert fundamentals.CACHE_FILE.is_file()
    assert fundamentals.get("^NSEI") is None


# ---------------------------------------------------------------- momentum ranking
def _universe(n_days=700, drifts=(0.0015, 0.001, 0.0005, 0.0, -0.0005, -0.001)):
    rng = np.random.default_rng(3)
    idx = pd.bdate_range("2022-01-03", periods=n_days)
    data = {f"S{i}.NS": 100 * np.exp(np.cumsum(d + rng.normal(0, 0.004, n_days))) for i, d in enumerate(drifts)}
    return pd.DataFrame(data, index=idx)


def test_ranking_pick_prefers_strongest_trend():
    close = _universe()
    fac = ranking.factors(close)
    assert ranking.pick(fac, close.index[-1], "mom_12_1", False, 2) == ["S0.NS", "S1.NS"]
    assert ranking.pick(fac, close.index[100], "mom_12_1", False, 2) == []   # too little history yet


def test_ranking_backtest_equals_list_when_holding_everything():
    close = _universe()
    fac = ranking.factors(close)
    res = ranking.backtest(close, fac, "mom_3", False, top_n=10, start="2023-03-01", end=None, cost=0.0)
    assert res["months"] > 6 and len(res["curve"]) == res["months"]
    assert res["cagr"] == pytest.approx(res["ew_cagr"]) and res["avg_turnover"] < 0.2
    top = ranking.backtest(close, fac, "mom_12_1", False, top_n=2, start="2023-03-01", end=None, cost=0.0)
    assert top["excess_cagr"] > 0


def test_ranking_compute_live(monkeypatch):
    close = _universe()
    monkeypatch.setattr(ranking.universe, "symbols_for", lambda k: [{"symbol": s, "name": s[:2]} for s in close])
    monkeypatch.setattr(ranking, "_load_close", lambda syms, start, workers=4, progress=None, period=None: close[syms])
    monkeypatch.setattr(ranking, "record", lambda: None)   # defaults: 12-1 month with the trend filter
    res = ranking.compute("test", top_n=2)
    assert res["method"]["variant"] == "mom_12_1" and res["method"]["trend_filter"]
    assert [r["rank"] for r in res["rows"]] == list(range(1, len(res["rows"]) + 1))
    assert sum(r["top"] for r in res["rows"]) == 2 and res["rows"][0]["symbol"] == "S0.NS"
    assert res["excluded_by_trend"] >= 1          # falling stocks sit below their 200-day average
    assert ranking.latest("test")["as_of"] == res["as_of"]


# ---------------------------------------------------------------- paper trading
def _signal(sym, as_of, score=60, action="STRONG BUY", atr=2.0):
    return {"symbol": sym, "name": sym, "action": action, "score": score, "as_of": as_of, "atr": atr,
            "rules": {"stop_mult": 1.5, "target_r": 2.5, "max_hold": 60, "trail_mult": 3.0}}


def test_paper_signal_fills_next_open_and_sizes_by_risk():
    df = ohlc(np.linspace(100, 104, 60))
    acct = paper._new_account("signals")
    sig_day = df.index[40].strftime("%Y-%m-%d")
    ev = paper.update_signals(acct, [_signal("AAA.NS", sig_day)], lambda s: df)
    assert ev["queued"] == 1 and acct["positions"][0]["status"] == "pending"
    ev = paper.update_signals(acct, [], lambda s: df)
    p = acct["positions"][0]
    assert ev["filled"] == 1 and p["status"] == "open"
    assert p["entry"] == pytest.approx(df["Open"].iloc[41]) and p["entry_date"] == df.index[41].strftime("%Y-%m-%d")
    assert p["qty"] == int(config.PAPER_CAPITAL * config.PAPER_RISK_PCT / 100 / 3.0)    # risk = 1.5 x ATR 2
    assert acct["cash"] < config.PAPER_CAPITAL and acct["equity"][-1]["date"] == df.index[-1].strftime("%Y-%m-%d")


def test_paper_signal_stop_out_and_position_cap(monkeypatch):
    close = np.r_[np.full(45, 100.0), np.full(15, 90.0)]
    df = ohlc(close)
    acct = paper._new_account("signals")
    paper.update_signals(acct, [_signal("AAA.NS", df.index[40].strftime("%Y-%m-%d"))], lambda s: df)
    paper.update_signals(acct, [], lambda s: df)
    assert not acct["positions"] and acct["closed"][0]["reason"] in ("stop", "trail")
    assert acct["closed"][0]["pnl"] < 0 and -1.2 < acct["closed"][0]["r"] < 0   # trailing stop beat the gap
    monkeypatch.setattr(config, "PAPER_MAX_POSITIONS", 3)
    rows = [_signal(f"S{i}.NS", df.index[50].strftime("%Y-%m-%d"), score=i) for i in range(6)]
    rows.append(_signal("B.NS", df.index[50].strftime("%Y-%m-%d"), score=99, action="BUY"))
    fresh = paper._new_account("signals")
    paper.update_signals(fresh, rows, lambda s: df)
    assert [p["symbol"] for p in fresh["positions"]] == ["S5.NS", "S4.NS", "S3.NS"]   # best scores, BUY ignored


def test_paper_momentum_monthly_rebalance():
    frames = {s: ohlc(np.linspace(100, 120, 80), start="2026-01-01") for s in ("A.NS", "B.NS", "C.NS")}
    load = frames.__getitem__
    acct = paper._new_account("momentum")
    jan = {"as_of": "2026-01-30", "rows": [{"symbol": "A.NS", "top": True}, {"symbol": "B.NS", "top": True},
                                           {"symbol": "C.NS", "top": False}]}
    paper.update_momentum(acct, jan, load)
    assert acct["pending_rebalance"]["target"] == ["A.NS", "B.NS"] and not acct["positions"]
    ev = paper.update_momentum(acct, jan, load)
    assert ev["bought"] == 2 and acct["last_rebalance"] == "2026-01" and acct["pending_rebalance"] is None
    vals = [p["qty"] * p["entry"] for p in acct["positions"]]
    assert vals[0] == pytest.approx(vals[1], rel=0.01) and sum(vals) <= config.PAPER_CAPITAL
    paper.update_momentum(acct, jan, load)
    assert acct["pending_rebalance"] is None          # same month: nothing new to do
    feb = {"as_of": "2026-02-27", "rows": [{"symbol": "B.NS", "top": True}, {"symbol": "C.NS", "top": True}]}
    paper.update_momentum(acct, feb, load)
    ev = paper.update_momentum(acct, feb, load)
    assert ev == {"bought": 1, "sold": 1, "rebalanced": True}
    assert {p["symbol"] for p in acct["positions"]} == {"B.NS", "C.NS"} and acct["closed"][0]["reason"] == "rebalance"


def test_paper_update_records_benchmark_and_summary():
    df = ohlc(np.linspace(100, 104, 60))
    nifty = ohlc(np.linspace(20000, 21000, 60))
    load = lambda s: nifty if s == paper.BENCH else df   # noqa: E731
    paper.update([_signal("AAA.NS", df.index[40].strftime("%Y-%m-%d"))], None, load)
    st = paper.read_state()
    assert st["accounts"]["signals"]["bench_start"]["close"] == pytest.approx(21000)
    pt = st["accounts"]["signals"]["equity"][-1]
    assert pt["bench"] == pytest.approx(nifty["Close"][pt["date"]])
    s = paper.summary(lambda sym: nifty)
    assert set(s["accounts"]) == {"signals", "momentum"} and s["accounts"]["signals"]["bench_return"] == 0
    paper.reset("signals")
    assert paper.read_state()["accounts"]["signals"]["positions"] == []


# ---------------------------------------------------------------- Telegram commands
def fake_analysis(sym, horizon, news):
    return {"symbol": f"{sym}.NS", "name": "Test Co", "horizon": {"label": horizon},
            "price": {"last": 100.0, "change_pct": 0.012},
            "verdict": {"action": "BUY", "score": 31, "confidence_label": "moderate", "summary": "Trend up.",
                        "warnings": ["Results in 3 days"], "track_record": None},
            "plan": {"long": {"entry_zone": [99.0, 100.5], "stop_loss": 94.0, "targets": [{"price": 110.0, "rr": 2.5}]},
                     "triggers": {}, "trailing_stop": {"long": 95.5}},
            "fundamentals": {"flags": [{"text": "High debt: 2.5x equity"}]},
            "insider": {"label": "buying", "days": 90}}


def test_telegram_commands():
    seen = []
    out = telegram_bot.handle("tcs 5d", analyze=lambda *a: seen.append(a) or fake_analysis(*a))
    assert seen == [("tcs", "short", True)]
    assert "BUY" in out and "Stop  94.00" in out and "(2.5R)" in out and "High debt" in out and "Insiders (90d): buying" in out
    assert telegram_bot.handle("/a").startswith("Usage")
    assert "/watch" in telegram_bot.handle("/help")
    assert telegram_bot.handle("/rank").startswith("No ranking yet")
    assert telegram_bot.handle("/nope").startswith("Unknown command")
    assert "Signals" in telegram_bot.handle("/paper")


def test_telegram_answers_only_the_configured_chat(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_CHAT_ID", "42")
    updates = {"ok": True, "result": [
        {"update_id": 7, "message": {"chat": {"id": 99}, "text": "/help"}},
        {"update_id": 8, "message": {"chat": {"id": 42}, "text": "/help"}},
        {"update_id": 9, "message": {"chat": {"id": 99}, "text": "/paper"}}]}
    monkeypatch.setattr(telegram_bot, "_call", lambda method, payload=None, timeout=20: updates)
    sent = []
    monkeypatch.setattr(telegram_bot, "send", lambda chat, text: sent.append(chat))
    assert telegram_bot.poll_once(None) == 10
    assert sent == ["42"] and userdata.read_json(telegram_bot.OFFSET_FILE, {})["offset"] == 10


# ---------------------------------------------------------------- Claude client and news reader
class FakeResp:
    def __init__(self, status, body):
        self.status_code, self._body, self.headers = status, body, {}
        self.text = json.dumps(body)

    def json(self):
        return self._body


def _ok(text, stop="end_turn"):
    return FakeResp(200, {"content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": text}],
                          "stop_reason": stop, "usage": {"input_tokens": 10, "output_tokens": 5}})


def test_claude_structured_request(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    calls = []

    def post(url, headers, data, timeout):
        calls.append((headers, json.loads(data)))
        return _ok('{"items": []}')

    monkeypatch.setattr(claude_client.requests, "post", post)
    parsed, usage = claude_client.structured("claude-opus-5-5", "sys", "user", {"type": "object"})
    assert parsed == {"items": []} and usage["output_tokens"] == 5
    headers, body = calls[0]
    assert headers["x-api-key"] == "test-key" and headers["anthropic-beta"] == claude_client.FALLBACK_BETA
    assert body["fallbacks"] == "default" and body["output_config"]["format"]["type"] == "json_schema"
    assert body["output_config"]["effort"] == "low" and "thinking" not in body and "temperature" not in body


def test_claude_errors_and_fallback_retry(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    replies = []
    monkeypatch.setattr(claude_client.requests, "post", lambda url, headers, data, timeout: replies.pop(0)(headers, data))

    replies[:] = [lambda h, d: _ok("", stop="refusal")]
    with pytest.raises(claude_client.LLMError, match="declined"):
        claude_client.structured("m", "s", "u", {})
    replies[:] = [lambda h, d: FakeResp(401, {"error": {"type": "authentication_error", "message": "bad key"}})]
    with pytest.raises(claude_client.LLMNotConfigured):
        claude_client.structured("m", "s", "u", {})
    second = {}
    replies[:] = [lambda h, d: FakeResp(400, {"error": {"type": "invalid_request_error", "message": "fallbacks not supported"}}),
                  lambda h, d: second.update(h=h, d=json.loads(d)) or _ok('{"ok": true}')]
    assert claude_client.structured("m", "s", "u", {})[0] == {"ok": True}
    assert "fallbacks" not in second["d"] and "anthropic-beta" not in second["h"]
    replies[:] = [lambda h, d: _ok("not json")]
    with pytest.raises(claude_client.LLMError, match="JSON"):
        claude_client.structured("m", "s", "u", {})


def test_claude_without_credentials(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.setattr(claude_client, "_ant_access_token", lambda: None)
    with pytest.raises(claude_client.LLMNotConfigured):
        claude_client.structured("m", "s", "u", {})


NEWS = [{"title": "ABC wins a large order", "publisher": "NSE filing", "kind": "filing",
         "providerPublishTime": time.time() - 86400},
        {"title": "ABC shares slip on profit taking", "publisher": "Wire", "providerPublishTime": time.time() - 2 * 86400}]


def test_llm_news_scores_are_cached(monkeypatch):
    calls = []

    def structured(system, user, schema, n_items):
        calls.append(n_items)
        assert "<items>" in user and "[0]" in user and "untrusted" in system
        return {"items": [{"index": 0, "sentiment": 0.8, "reason": "big order"},
                          {"index": 1, "sentiment": -0.1, "reason": "noise"}]}, {}

    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setattr(llm_provider.llm_client, "structured", structured)
    prov = llm_provider.LLMNewsProvider()
    monkeypatch.setattr(prov, "gather", lambda s, c: list(NEWS))
    first = prov.analyze("ABC.NS", "ABC Ltd")
    second = prov.analyze("ABC.NS", "ABC Ltd")
    assert calls == [2] and llm_provider.CACHE_FILE.is_file()
    assert first.available and first.score > 0.4 and first.confidence == pytest.approx(0.24)
    assert second.score == first.score and "0 new" in second.summary and "on Groq" in second.summary
    assert first.items[0].reason == "big order" and first.provider == "Groq news reader"


def _keyword_fallback(monkeypatch):
    from app.news import official
    monkeypatch.setattr(official.OfficialNewsProvider, "analyze",
                        lambda self, s, c: llm_provider.NewsSentiment(provider="official", available=True, summary="2 filings."))


def test_llm_news_falls_back_without_a_key(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    _keyword_fallback(monkeypatch)
    prov = llm_provider.LLMNewsProvider()
    monkeypatch.setattr(prov, "gather", lambda s, c: pytest.fail("no key: nothing should be fetched twice"))
    res = prov.analyze("ABC.NS", "ABC Ltd")
    assert res.provider == "official" and res.summary.startswith("No Groq API key: set GROQ_API_KEY")


def test_llm_news_falls_back_when_rate_limited(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    _keyword_fallback(monkeypatch)

    def limited(*a, **k):
        raise llm_client.LLMRateLimited("Groq rate limit reached; calls resume in 5 min")

    monkeypatch.setattr(llm_provider.llm_client, "structured", limited)
    prov = llm_provider.LLMNewsProvider()
    monkeypatch.setattr(prov, "gather", lambda s, c: list(NEWS))
    assert prov.analyze("ABC.NS", "ABC Ltd").summary.startswith("Groq rate limit reached")


def test_llm_client_picks_provider_and_model(monkeypatch):
    assert (llm_client.provider(), llm_client.model()) == ("groq", "openai/gpt-oss-120b")
    monkeypatch.setattr(config, "LLM_PROVIDER", "claude")
    assert (llm_client.label(), llm_client.model(), llm_client.key_name()) == ("Claude", "claude-opus-5-5", "ANTHROPIC_API_KEY")
    monkeypatch.setattr(config, "LLM_MODEL", "custom-model")
    assert llm_client.model() == "custom-model"
    monkeypatch.setattr(config, "LLM_PROVIDER", "nonsense")
    assert llm_client.provider() == "groq"


class GroqResp(FakeResp):
    def __init__(self, status, body, headers=None):
        super().__init__(status, body)
        self.headers = headers or {}


def _groq_ok(text, finish="stop", headers=None):
    return GroqResp(200, {"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": finish}],
                          "usage": {"prompt_tokens": 50, "completion_tokens": 20}}, headers)


@pytest.fixture
def groq(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setattr(groq_client, "_state", {"blocked_until": 0.0})
    sleeps, calls, replies = [], [], []
    monkeypatch.setattr(groq_client.time, "sleep", sleeps.append)

    def post(url, headers, data, timeout):
        calls.append((url, headers, json.loads(data)))
        return replies.pop(0)

    monkeypatch.setattr(groq_client.requests, "post", post)
    return calls, replies, sleeps


def test_groq_request_shape(groq):
    calls, replies, _ = groq
    replies.append(_groq_ok('{"items": []}'))
    parsed, usage = groq_client.structured("openai/gpt-oss-120b", "sys", "user", {"type": "object"}, max_tokens=900)
    url, headers, body = calls[0]
    assert parsed == {"items": []} and usage == {"input_tokens": 50, "output_tokens": 20}
    assert url == "https://api.groq.com/openai/v1/chat/completions" and headers["Authorization"] == "Bearer test-key"
    assert body["response_format"]["type"] == "json_schema" and body["response_format"]["json_schema"]["strict"] is True
    assert body["reasoning_effort"] == "low" and body["include_reasoning"] is False
    assert body["max_completion_tokens"] == 900 and [m["role"] for m in body["messages"]] == ["system", "user"]


def test_groq_json_object_mode_for_other_models(groq):
    calls, replies, _ = groq
    replies.append(_groq_ok('{"items": []}'))
    groq_client.structured("some/other-model", "sys", "user", {"type": "object", "title": "S"})
    body = calls[0][2]
    assert body["response_format"] == {"type": "json_object"} and '"title": "S"' in body["messages"][0]["content"]
    assert "reasoning_effort" not in body
    replies[:] = [GroqResp(400, {"error": {"message": "response_format json_schema is not supported by this model"}}),
                  _groq_ok('{"ok": 1}')]
    assert groq_client.structured("openai/gpt-oss-20b", "s", "u", {})[0] == {"ok": 1}
    assert calls[-1][2]["response_format"] == {"type": "json_object"}


def test_groq_rate_limits(groq):
    calls, replies, sleeps = groq
    replies[:] = [GroqResp(429, {"error": {"message": "TPM"}}, {"retry-after": "3"}), _groq_ok('{"a": 1}')]
    assert groq_client.structured("openai/gpt-oss-120b", "s", "u", {})[0] == {"a": 1} and sleeps == [3.0]
    replies[:] = [GroqResp(429, {"error": {"message": "RPD"}}, {"retry-after": "3600"})]
    with pytest.raises(groq_client.LLMRateLimited):
        groq_client.structured("openai/gpt-oss-120b", "s", "u", {})
    n = len(calls)
    with pytest.raises(groq_client.LLMRateLimited):          # paused: no request is sent at all
        groq_client.structured("openai/gpt-oss-120b", "s", "u", {})
    assert len(calls) == n and 3500 < groq_client.blocked_for() <= 3600


def test_groq_pauses_when_daily_requests_run_out(groq):
    calls, replies, _ = groq
    replies.append(_groq_ok('{"a": 1}', headers={"x-ratelimit-remaining-requests": "0",
                                                 "x-ratelimit-reset-requests": "2m59.56s"}))
    groq_client.structured("openai/gpt-oss-120b", "s", "u", {})
    assert 170 < groq_client.blocked_for() <= 180


def test_groq_errors(groq, monkeypatch):
    _, replies, _ = groq
    replies.append(GroqResp(401, {"error": {"message": "Invalid API Key", "code": "invalid_api_key"}}))
    with pytest.raises(groq_client.LLMNotConfigured, match="invalid_api_key"):
        groq_client.structured("openai/gpt-oss-120b", "s", "u", {})
    replies.append(_groq_ok('{"items": [', finish="length"))
    with pytest.raises(groq_client.LLMError, match="cut off"):
        groq_client.structured("openai/gpt-oss-120b", "s", "u", {})
    replies.append(_groq_ok("not json"))
    with pytest.raises(groq_client.LLMError, match="JSON"):
        groq_client.structured("openai/gpt-oss-120b", "s", "u", {})
    monkeypatch.delenv("GROQ_API_KEY")
    with pytest.raises(groq_client.LLMNotConfigured, match="GROQ_API_KEY"):
        groq_client.structured("openai/gpt-oss-120b", "s", "u", {})


# ---------------------------------------------------------------- Angel One stop-loss orders
@pytest.fixture
def broker(monkeypatch):
    monkeypatch.setattr(config, "ANGEL_ORDERS", True)
    monkeypatch.setattr(angel_one, "available", lambda: True)
    held = {"qty": 10}
    monkeypatch.setattr(angel_one, "holdings", lambda: [{"symbol": "TCS.NS", "qty": held["qty"], "ltp": 3500.0}])
    monkeypatch.setattr(angel_one, "lookup", lambda s, ins=None: ("NSE", "11536", "TCS-EQ"))
    sent = []

    def once(path, body):
        sent.append((path, body))
        return {"status": True, "message": "SUCCESS", "data": {"id": 123}}

    monkeypatch.setattr(angel_orders, "_once", once)
    return held, sent


def test_orders_are_off_by_default(monkeypatch):
    monkeypatch.setattr(config, "ANGEL_ORDERS", False)
    with pytest.raises(angel_orders.OrderError, match="switched off"):
        angel_orders.preview("TCS.NS", 3300)
    assert angel_orders.rules() == []


def test_stoploss_preview_validates(broker):
    with pytest.raises(angel_orders.OrderError, match="below the last price"):
        angel_orders.preview("TCS.NS", 3600)
    with pytest.raises(angel_orders.OrderError, match="quantity"):
        angel_orders.preview("TCS.NS", 3300, qty=11)
    with pytest.raises(angel_orders.OrderError, match="not in your Angel One holdings"):
        angel_orders.preview("INFY.NS", 1400)
    with pytest.raises(angel_orders.OrderError, match="at or below the trigger"):
        angel_orders.preview("TCS.NS", 3300, limit=3310)
    p = angel_orders.preview("TCS.NS", 3300.03)
    o = p["order"]
    assert (o["transactiontype"], o["triggerprice"], o["price"], o["qty"]) == ("SELL", 3300.0, 3267.0, 10)
    assert broker[1] == []                     # a preview sends nothing


def test_stoploss_place_needs_confirmation_and_is_single_use(broker):
    held, sent = broker
    pid = angel_orders.preview("TCS.NS", 3300, qty=5)["preview_id"]
    with pytest.raises(angel_orders.OrderError, match="not confirmed"):
        angel_orders.place(pid, False)
    r = angel_orders.place(pid, True)
    assert r["rule_id"] == 123 and sent[0][0] == angel_orders.CREATE and sent[0][1]["qty"] == 5
    with pytest.raises(angel_orders.OrderError, match="expired or was already used"):
        angel_orders.place(pid, True)
    pid = angel_orders.preview("TCS.NS", 3300)["preview_id"]
    held["qty"] = 4                                    # sold some shares since the preview
    with pytest.raises(angel_orders.OrderError, match="fewer shares"):
        angel_orders.place(pid, True)
    log = userdata.read_jsonl(angel_orders.LOG)
    assert [x["kind"] for x in log] == ["preview", "placed", "preview"]
    assert "key" not in json.dumps(log).lower() and "jwt" not in json.dumps(log).lower()


def test_gtt_falls_back_to_service_prefix(monkeypatch):
    paths = []

    def once(path, body):
        paths.append(path)
        if len(paths) == 1:
            raise angel_one.AngelError("HTTP 404", "HTTP404")
        return {"data": {"id": 1}}

    monkeypatch.setattr(angel_orders, "_once", once)
    angel_orders._gtt(angel_orders.CREATE, {})
    assert paths == [angel_orders.CREATE, angel_orders.ALT_PREFIX + angel_orders.CREATE]


def test_order_request_is_not_retried_on_network_error(monkeypatch):
    calls = []
    monkeypatch.setattr(angel_one, "_ensure_session", lambda: None)

    def post(path, body):
        calls.append(path)
        raise requests.ConnectionError("reset")

    monkeypatch.setattr(angel_one, "_post", post)
    with pytest.raises(angel_orders.OrderError, match="may or may not have been placed"):
        angel_orders._once(angel_orders.CREATE, {})
    assert calls == [angel_orders.CREATE]
