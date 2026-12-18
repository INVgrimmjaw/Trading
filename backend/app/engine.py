"""Orchestrates one analysis: data -> indicators -> patterns -> signals ->
reliability weighting -> technical score + ML + news -> verdict + trade plan."""
import math
import time
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from . import config
from .analysis import (backtest, candlesticks, chart_patterns, indicators, ml_model, plan_sim, priors, regime,
                       scoring, signals, trade_plan)
from .data import events, fundamentals, market_data, nse_delivery
from .news import get_provider, insider
from .news import log as news_log

_result_cache: Dict[Any, Any] = {}

DISCLAIMER = ("Educational tool, not financial advice. Signals are probabilistic and are often wrong; "
              "past pattern performance does not guarantee future results. Always use a stop-loss and size "
              "positions so a loss is affordable.")


def clean(obj: Any) -> Any:
    """Make a structure JSON-safe (numpy types, NaN/inf -> None)."""
    if isinstance(obj, dict):
        return {str(k): clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        f = float(obj)
        return None if (math.isnan(f) or math.isinf(f)) else f
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, (pd.Timestamp,)):
        return obj.strftime("%Y-%m-%d")
    return obj


def _date(ts: pd.Timestamp) -> str:
    return ts.strftime("%Y-%m-%d")


def _bars_ago(raw_col: pd.Series, window: int) -> int:
    tail = raw_col.fillna(0).to_numpy()[-window:]
    nz = np.nonzero(tail)[0]
    return int(len(tail) - 1 - nz[-1]) if len(nz) else 0


def _event_name(sid: str, direction: int) -> str:
    if sid in candlesticks.NAMES:
        return candlesticks.NAMES[sid][0 if direction > 0 else 1]
    names = {
        "ma_cross": ("Golden cross", "Death cross"),
        "donchian_breakout": ("55-day breakout", "55-day breakdown"),
        "supertrend_flip": ("Supertrend up", "Supertrend down"),
        "macd_cross": ("MACD bull cross", "MACD bear cross"),
        "rsi_reversal": ("RSI leaves oversold", "RSI leaves overbought"),
        "bb_squeeze": ("Squeeze breakout", "Squeeze breakdown"),
    }
    pair = names.get(sid)
    return pair[0 if direction > 0 else 1] if pair else signals.META[sid]["name"]


def build_frames(df: pd.DataFrame, bench: Optional[pd.DataFrame], delivery: Optional[pd.Series] = None):
    """Indicators, patterns and signal frames for one price history."""
    ind = indicators.compute(df)
    weekly = indicators.weekly_trend(df)
    structure = chart_patterns.analyze_structure(ind)
    raw = signals.build(ind, structure, weekly, bench, delivery)
    active = signals.apply_windows(raw)
    warmup = int(ind["sma200"].notna().to_numpy().argmax())
    return ind, structure, raw, active, warmup


def analyze(query: str, horizon_key: str = config.DEFAULT_HORIZON, include_news: bool = True) -> Dict[str, Any]:
    if horizon_key not in config.HORIZONS:
        raise ValueError(f"horizon must be one of {list(config.HORIZONS)}")
    listing = market_data.resolve(query)
    symbol = listing["symbol"]
    key = (symbol, horizon_key, include_news)
    hit = _result_cache.get(key)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    result = clean(_analyze(listing, horizon_key, include_news))
    _result_cache[key] = (time.time(), result)
    if result.get("news"):
        try:   # feeds the measured news weight (app/news/log.py)
            news_log.record(symbol, result["as_of"], result["price"]["last"], result["news"])
        except OSError:
            pass
    return result


def _analyze(listing: Dict[str, str], horizon_key: str, include_news: bool) -> Dict[str, Any]:
    t0 = time.time()
    hz = config.HORIZONS[horizon_key]
    h = hz["days"]
    symbol = listing["symbol"]
    df, meta = market_data.get_history(symbol)
    if len(df) < config.MIN_BARS:
        raise market_data.InsufficientData(
            f"{symbol} has only {len(df)} daily bars; at least {config.MIN_BARS} are needed.")

    bench_sym, bench_name = market_data.benchmark_for(symbol)
    bench: Optional[pd.DataFrame] = None
    if bench_sym.upper() != symbol.upper():
        try:
            bench, _ = market_data.get_history(bench_sym)
        except Exception:
            bench = None

    try:
        delivery = nse_delivery.for_symbol(symbol)
    except Exception:
        delivery = None
    ind, structure, raw, active, warmup = build_frames(df, bench, delivery)
    close = ind["Close"]
    n = len(ind)

    prior = priors.edges(horizon_key)
    knots = priors.scale(horizon_key) if prior else None
    prior_meta = priors.meta() or {}
    fwd = backtest.forward_returns(close, h)
    rel = backtest.signal_reliability(raw, fwd, h, start=warmup, prior=prior)
    reg_edges = priors.regime_edges(horizon_key) if prior else None
    reg_labels = regime.labels(bench, ind.index) if reg_edges else None
    sc = scoring.score_series(active, rel, knots, reg_labels, reg_edges)
    if knots is None:  # uncalibrated: score relative to this stock's own history
        sc = scoring.score_series(active, rel, scoring.knots_from(sc["raw"]["total"].iloc[warmup:]))
    knots = sc["knots"]
    slope = scoring.center_slope(knots)
    tech = float(sc["points"].iloc[-1]) / 100
    last_raw = sc["raw"].iloc[-1]
    last_contrib = sc["contrib"].iloc[-1]

    ml = ml_model.run(ind, raw, h)
    news = None
    if include_news:
        name = meta.get("longName") or meta.get("shortName") or listing.get("name") or symbol
        news = get_provider().analyze(symbol, name)
    news_mult = news_log.multiplier()

    # ---- Blend -------------------------------------------------------------
    parts = [{"key": "technical", "label": "Technical patterns", "score": tech, "weight": config.TECH_WEIGHT}]
    if ml:
        parts.append({"key": "ml", "label": "ML model", "score": ml["score"],
                      "weight": config.ML_WEIGHT * ml["skill"]})
    if news is not None and news.available:
        parts.append({"key": "news", "label": "News sentiment", "score": news.score,
                      "weight": config.NEWS_WEIGHT * news.confidence * news_mult})
    wsum = sum(p["weight"] for p in parts)
    final = 100 * sum(p["score"] * p["weight"] for p in parts) / wsum
    for p in parts:
        p["share"] = p["weight"] / wsum
        p["score"] = p["score"] * 100
    action = scoring.verdict(final, config.BUY_THRESHOLD, config.STRONG_THRESHOLD)

    # ---- Per-signal detail and contributions ------------------------------
    # Contributions are shown in score points (raw x the scale's central slope).
    sig_rows: List[Dict[str, Any]] = []
    last_active = active.iloc[-1]
    row = ind.iloc[-1]
    cur_regime = regime.current(bench)
    cur_edges = (reg_edges or {}).get(cur_regime["key"]) if (reg_edges and cur_regime) else None
    for sid in raw.columns:
        m = signals.META[sid]
        v = last_active[sid]
        r = rel[sid]
        val = None if pd.isna(v) else float(v)
        is_active = val is not None and (m["kind"] == "state" or val != 0)
        side = "bull" if (val or 0) > 0 else ("bear" if (val or 0) < 0 else None)
        used = r[side]["used_edge"] if side else 0.0
        if side and cur_edges and side in (cur_edges.get(sid) or {}):
            used = cur_edges[sid][side]["edge"]
        contribution = float(last_contrib.get(sid, 0.0)) * slope if is_active else 0.0
        detail = ""
        if is_active:
            ago = _bars_ago(raw[sid], m["window"]) if m["kind"] == "event" else 0
            detail = signals.describe(sid, val or 0.0, row, ago)
        sig_rows.append({
            "id": sid, "name": m["name"], "category": m["category"], "kind": m["kind"],
            "value": val, "active": bool(is_active), "textbook": int(np.sign(val or 0)),
            "vote": int(np.sign(contribution)) if abs(contribution) >= 0.05 else 0,
            # Only call it contrarian when the reversed edge is material (>= 1 point).
            "used_edge": used, "contrarian": bool(side and used <= -0.01),
            "contribution": contribution, "detail": detail, "reliability": r,
        })
    sig_rows.sort(key=lambda s: -abs(s["contribution"]))

    direction = 1 if final > 0 else -1

    def reason(s: Dict[str, Any]) -> Dict[str, Any]:
        text = s["detail"]
        if s["contrarian"]:
            text += (" - historically followed by rebounds more often than usual" if s["contribution"] > 0
                     else " - historically followed by pullbacks more often than usual")
        return {"text": text, "signal": s["name"], "contribution": s["contribution"], "contrarian": s["contrarian"]}

    supporting = [reason(s) for s in sig_rows if s["contribution"] * direction > 0.3][:5]
    opposing = [reason(s) for s in sig_rows if s["contribution"] * direction < -0.3][:3]

    categories = []
    for c in sc["raw"].columns:
        if c == "total":
            continue
        cs = [s for s in sig_rows if s["category"] == c and s["active"]]
        categories.append({"key": c, "label": signals.CATEGORIES[c]["label"], "score": float(last_raw[c]) * slope,
                           "edge_pp": float(last_raw[c]) * 100,
                           "bullish": sum(1 for s in cs if s["vote"] > 0),
                           "bearish": sum(1 for s in cs if s["vote"] < 0),
                           "neutral": sum(1 for s in cs if s["vote"] == 0)})
    # Score 0 is the median historical reading, not a raw sum of zero.
    baseline_offset = -knots[3] * slope

    # ---- Validation & confidence -----------------------------------------
    validation = backtest.stock_validation(raw, active, close, h, warmup, prior, knots if prior else None,
                                           prior_meta.get("prior_end"), config.BUY_THRESHOLD, config.COST_PER_SIDE,
                                           points=sc["points"] if prior else None)
    plan_cal = priors.plan(horizon_key) if prior else None
    plan_params = (plan_cal or {}).get("params") or {"stop_mult": float(hz["atr_mult"]), "target_r": 2.5,
                                                    "max_hold": 2 * h, "trail_mult": plan_sim.TRAIL_MULT}
    if prior and prior_meta.get("prior_end"):
        replay_start = max(warmup, int(np.searchsorted(close.index.values,
                                                       np.datetime64(pd.Timestamp(prior_meta["prior_end"])),
                                                       side="right")))
    else:
        replay_start = warmup
    plan_replay = plan_sim.replay(ind, sc["points"], plan_params, config.BUY_THRESHOLD, config.COST_PER_SIDE,
                                  replay_start)
    if plan_replay is not None:
        plan_replay["out_of_sample"] = bool(prior)
    record = priors.track_record(symbol, horizon_key)
    track = None
    if record:
        b = next((x for x in record["buckets"] if x["action"] == action), None)
        if b and b["n"]:
            base = record["base_up_rate"] if b["direction"] >= 0 else 1 - record["base_up_rate"]
            track = {"action": action, "hit_rate": b["hit_rate"], "base_rate": base, "n": b["n"],
                     "avg_return": b["avg_return"], "market": record["market"], "symbols": record["symbols"],
                     "period": [prior_meta.get("eval_start"), prior_meta.get("eval_end")],
                     "measures": "price higher" if b["direction"] >= 0 else "price lower"}
    absw = sum(abs(c["score"]) for c in categories) or 1.0
    agreement = sum(abs(c["score"]) for c in categories if np.sign(c["score"]) == direction) / absw
    if action == "HOLD":
        confidence = 20 + 60 * (1 - min(1.0, abs(final) / config.BUY_THRESHOLD))
    else:
        quality = 0.5
        if track and track["action"] != "HOLD":
            quality = float(np.clip(0.5 + (track["hit_rate"] - track["base_rate"]) / 0.08, 0, 1))
        confidence = 100 * (0.4 * min(1.0, abs(final) / 60) + 0.3 * agreement + 0.3 * quality)
    data_source = meta.get("data_source") or {}
    warnings_: List[str] = list(data_source.get("warnings") or [])
    deep_downtrend = bool(row.Close < row.sma200 * 0.8 and float(last_active.get("weekly_trend", 0) or 0) < 0)
    if "BUY" in action and deep_downtrend:
        # Calibration says these dips rebounded well, but the basket is survivors
        # (today's index members). A company in structural decline does not rebound.
        confidence = min(confidence, 64.0)
        warnings_.append("Deep downtrend: price is over 20% below its 200-day average and the weekly trend is down. "
                         "In the calibration basket such dips usually rebounded, but that basket is today's index "
                         "members (survivors). If the business itself is deteriorating, rebounds can fail; keep the "
                         "stop-loss. Confidence is capped at Medium.")
    try:
        event = events.guard(symbol, h, ind.index[-1].date())
    except Exception:
        event = None
    if event and event["within_horizon"] and action != "HOLD":
        confidence = min(confidence, 64.0)
        days = event["business_days"]
        when = "today" if days == 0 else (f"in {days} trading day" + ("s" if days != 1 else ""))
        warnings_.append(f"Quarterly results are due {when} ({event['results_date']}), inside this "
                         f"{h}-day horizon. Results can gap the price past any stop-loss, and chart signals "
                         f"cannot anticipate them. Consider waiting for the results or trading smaller. "
                         f"Confidence is capped at Medium.")
    try:
        fund = fundamentals.get(symbol)
    except Exception:
        fund = None
    if fund and fund["quality"] == "weak" and "BUY" in action:
        confidence = min(confidence, 64.0)
        reds = "; ".join(x["text"] for x in fund["flags"] if x["level"] == "red")
        warnings_.append(f"Weak fundamentals: {reds}. A chart can look strong while the business deteriorates. "
                         f"This check is not backtested (free history is too short); the journal tracks it. "
                         f"Confidence is capped at Medium.")
    try:
        insiders = insider.summary(symbol)
    except Exception:
        insiders = None
    conf_label = "High" if confidence >= 65 else ("Medium" if confidence >= 45 else "Low")
    if "SELL" in action:
        warnings_.append("SELL readings have been the weakest verdicts out of sample (see track record). "
                         "Treat SELL as 'avoid / protect profits', not as a reason to short.")

    # ---- Trade plan -------------------------------------------------------
    recent = raw.iloc[-3:]
    brk_cols = ["donchian_breakout", "triangle_breakout", "double_pattern", "head_shoulders", "bb_squeeze"]
    brk_up = bool((recent[brk_cols] > 0).any().any())
    brk_dn = bool((recent[brk_cols] < 0).any().any())
    # Patterns whose trigger is far from price are not actionable yet.
    atr_now = float(ind["atr"].iloc[-1])
    structure["pending"] = [p for p in structure["pending"]
                            if p.get("trigger") is None or abs(p["trigger"] - float(close.iloc[-1])) <= 4 * atr_now]
    plan = trade_plan.build(ind, structure, action, hz, brk_up, brk_dn, plan_params,
                            calibrated=plan_cal is not None)
    if plan_cal:
        plan["record"] = {k: plan_cal.get(k) for k in ("oos", "default_oos", "train", "default_params",
                                                        "period_train", "selection")}

    # ---- Patterns & chart -------------------------------------------------
    chart_start = max(0, n - config.CHART_BARS)
    patterns: List[Dict[str, Any]] = []
    for e in structure["events"]:
        if e["idx"] >= chart_start:
            patterns.append({**e, "date": _date(ind.index[e["idx"]])})
    marker_sids = [s for s in raw.columns if s.startswith("cdl_") or s in
                   ("gap", "ma_cross", "donchian_breakout", "supertrend_flip", "bb_squeeze")]
    for sid in marker_sids:
        col = raw[sid].to_numpy()
        lookback = n - 120 if sid.startswith("cdl_") or sid == "gap" else chart_start
        for i in np.nonzero(np.nan_to_num(col))[0]:
            if i >= max(lookback, chart_start):
                d = int(np.sign(col[i]))
                patterns.append({"idx": int(i), "date": _date(ind.index[i]), "name": _event_name(sid, d),
                                 "direction": d, "kind": "candlestick" if sid.startswith("cdl_") else "signal",
                                 "detail": signals.META[sid]["name"], "signal": sid,
                                 "reliability": rel[sid]["bull" if d > 0 else "bear"]})
    patterns.sort(key=lambda p: -p["idx"])

    def series(col: str, start: int = chart_start, digits: int = 4) -> List[Dict[str, Any]]:
        s = ind[col].iloc[start:]
        return [{"time": _date(t), "value": round(float(v), digits)} for t, v in s.items() if not pd.isna(v)]

    seg = ind.iloc[chart_start:]
    candles = [{"time": _date(t), "open": float(r.Open), "high": float(r.High), "low": float(r.Low),
                "close": float(r.Close), "volume": float(r.Volume)} for t, r in seg.iterrows()]
    trendlines = []
    for tl in structure["trendlines"]:
        trendlines.append({"name": tl["name"], **{
            side: [{"time": _date(ind.index[min(int(i), n - 1)]), "value": float(v)} for i, v in tl[side]]
            for side in ("upper", "lower")}})
    prev_close = float(ind["Close"].iloc[-2])
    price = float(row.Close)
    currency = meta.get("currency") or ""

    summary_bits = []
    agree = [c["label"].lower() for c in categories if np.sign(c["score"]) == direction and abs(c["score"]) >= 5]
    disagree = [c["label"].lower() for c in categories if np.sign(c["score"]) == -direction and abs(c["score"]) >= 5]
    if agree:
        summary_bits.append(f"{'bullish' if direction > 0 else 'bearish'} evidence from {', '.join(agree)}")
    if disagree:
        summary_bits.append(f"pushback from {', '.join(disagree)}")
    summary = (f"Score {final:+.0f} on a -100..+100 scale for a {h}-day horizon"
               + (": " + "; ".join(summary_bits) if summary_bits else "") + ".")

    return {
        "symbol": symbol,
        "name": meta.get("longName") or meta.get("shortName") or listing.get("name") or symbol,
        "exchange": meta.get("fullExchangeName") or listing.get("exchange") or meta.get("exchangeName", ""),
        "currency": currency,
        "as_of": _date(ind.index[-1]),
        "data_source": data_source,
        "horizon": {"key": horizon_key, "days": h, "label": hz["label"]},
        "regime": {**cur_regime, "scoring": "regime" if reg_edges else "global",
                   "selection": priors.regime_scoring(horizon_key)} if cur_regime else None,
        "events": event,
        "fundamentals": fund,
        "insider": insiders,
        "signal_count": int(raw.shape[1]),
        "delivery": ({"available": True, "last_pct": float(delivery.iloc[-1]),
                      "last_date": _date(delivery.index[-1]),
                      "avg20": float(delivery.iloc[-20:].mean())} if delivery is not None and len(delivery)
                     else None),
        "benchmark": {"symbol": bench_sym, "name": bench_name, "used": bench is not None},
        "price": {
            "last": price, "change": price - prev_close, "change_pct": price / prev_close - 1,
            "high52": float(row.high52w), "low52": float(row.low52w), "atr": float(row.atr),
            "rsi": float(row.rsi), "vol_ratio": float(row.vol_ratio),
        },
        "verdict": {
            "action": action, "score": final, "confidence": confidence, "confidence_label": conf_label,
            "summary": summary,
            "reasons_for": supporting,
            "reasons_against": opposing,
            "track_record": track,
            "warnings": warnings_,
            "probability_up": ml["probability_up"] if ml and ml["skill"] > 0 else None,
        },
        "components": parts,
        "categories": categories,
        "baseline_offset": baseline_offset,
        "signals": sig_rows,
        "patterns": patterns[:60],
        "pending_patterns": structure["pending"],
        "plan": plan,
        "validation": {"stock": validation, "ml": ml, "base_up_rate": rel["_base_up"], "plan": plan_replay,
                       "track_record": record,
                       "weights": {"pooled": prior is not None,
                                   **{k: prior_meta.get(k) for k in ("prior_start", "prior_end", "eval_start",
                                                                     "eval_end", "created", "tickers")}}},
        "news": ({**news.to_dict(), "weight_multiplier": news_mult} if news is not None else None),
        "chart": {
            "candles": candles,
            "ema20": series("ema20"), "sma50": series("sma50"), "sma200": series("sma200"),
            "rsi": series("rsi", digits=2),
            "trendlines": trendlines,
        },
        "thresholds": {"buy": config.BUY_THRESHOLD, "strong": config.STRONG_THRESHOLD},
        "disclaimer": DISCLAIMER,
        "elapsed_ms": int((time.time() - t0) * 1000),
    }
