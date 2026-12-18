"""Build app/analysis/priors.json.

Basket: the current Nifty 200 members plus 50 US large caps (app/universe.py).

1. Pooled edges: every signal's hit rate over the base rate, measured across the
   basket on PRIOR_START..PRIOR_END.
2. Market regime: the same edges measured separately in bull / mixed / bear
   markets (shrunk toward the pooled edge). Adopted only if, fitted on
   PRIOR_START..SELECT_END, they ranked SELECT_END..PRIOR_END outcomes better
   (AUC) than the single pooled edge by more than AUC_MARGIN.
3. Score scale: quantiles of the resulting raw score over the prior period, so
   the -100..100 score means the same thing for every stock.
4. Trade-plan rules: the stop width (x ATR) / profit target (R multiple) pair with
   the best R per stock-year on PRIOR_START..SELECT_END (app/analysis/plan_sim.py's
   grid) replaces the default rules only if it also beats them on SELECT_END..PRIOR_END.
5. Track record: verdicts and the chosen plan replayed on EVAL_START..today, a
   period none of the above was fitted on, per market and pooled.

Run from backend/:   python -m app.calibrate        (about 15-30 minutes, needs internet)
The first run also downloads NSE delivery files back to 2013 (about 3,500 small
files). Re-run every few months to refresh. priors.json is replaced only at the end.
"""
import argparse
import json
import os
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from . import config, universe
from .analysis import backtest, plan_sim, priors, regime, scoring, signals
from .data import market_data, nse_delivery
from .engine import build_frames

BENCH = {"us": "^GSPC", "india": "^NSEI"}
DATA_START = "2013-01-01"   # one year of indicator warm-up before the prior window
PRIOR_START = "2014-01-01"
SELECT_END = "2020-12-31"   # regime selection: fit up to here, compare on the years after
PRIOR_END = "2024-12-31"
AUC_MARGIN = 0.002
MIN_PLAN_TRADES = 500
KEEP_COLS = ["Open", "High", "Low", "Close", "atr"]
BUCKETS = [("STRONG BUY", 1), ("BUY", 1), ("HOLD", 0), ("SELL", -1), ("STRONG SELL", -1)]
KINDS = {sid: m["kind"] for sid, m in signals.META.items()}


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def baskets() -> Dict[str, List[str]]:
    return {"us": list(universe.US_LARGE_CAPS), "india": [r["symbol"] for r in universe.index_members("nifty200")]}


def _pos(index: pd.DatetimeIndex, day: str, side: str = "left") -> int:
    return int(np.searchsorted(index.values, np.datetime64(pd.Timestamp(day)), side=side))


def load_delivery(symbols: List[str], download: bool) -> pd.DataFrame:
    if download:
        log("NSE delivery files: downloading missing days since 2013 ...")
        counts = nse_delivery.ensure(date(2013, 1, 1), workers=3)
        log(f"  {counts or 'all cached'}")
    days = nse_delivery.build_panel()
    panel = nse_delivery.panel_frame([s[:-3] for s in symbols if s.endswith(".NS")])
    log(f"  delivery panel: {days} trading days, {panel.shape[1]} basket symbols")
    return panel


def load_frames(bk: Dict[str, List[str]], delivery: pd.DataFrame, workers: int = 4) -> Dict[str, Dict[str, Any]]:
    frames: Dict[str, Dict[str, Any]] = {}
    for market, tickers in bk.items():
        bench, _ = market_data.get_history(BENCH[market], start=DATA_START)

        def one(sym: str):
            df, _ = market_data.get_history(sym, start=DATA_START)
            deliv = delivery.get(sym[:-3]) if market == "india" else None
            ind, _, raw, active, warmup = build_frames(df, bench, deliv)
            idx = ind.index
            return {"market": market, "ind": ind[KEEP_COLS].copy(), "raw": raw.astype("float32"),
                    "active": active.astype("float32"), "regime": regime.labels(bench, idx),
                    "train_start": max(warmup, _pos(idx, PRIOR_START)),
                    "select_end": _pos(idx, SELECT_END, "right"),
                    "eval_start": _pos(idx, PRIOR_END, "right")}

        def safe(sym: str):
            try:
                return sym, one(sym), None
            except Exception as e:   # one bad ticker should not stop calibration
                return sym, None, e

        with ThreadPoolExecutor(max_workers=workers) as ex:
            for sym, fr, err in ex.map(safe, tickers):
                if fr is None:
                    log(f"  skip {sym}: {err}")
                else:
                    frames[sym] = fr
        log(f"  {market}: {sum(1 for f in frames.values() if f['market'] == market)} of {len(tickers)} loaded")
    return frames


def pooled_edges(frames: Dict[str, Dict[str, Any]], h: int, end_key: str = "eval_start",
                 regime_name: Optional[str] = None) -> Dict[str, Any]:
    """Pooled edges per market and 'global', on [train_start, end - h), optionally only in one regime."""
    markets = sorted({f["market"] for f in frames.values()}) + ["global"]
    acc: Dict[str, Any] = {m: defaultdict(lambda: defaultdict(lambda: {"n": 0.0, "hits": 0.0, "exp": 0.0}))
                           for m in markets}
    for fr in frames.values():
        fwd = backtest.forward_returns(fr["ind"]["Close"], h)
        if regime_name is not None:
            fwd = fwd.where((fr["regime"] == regime_name).to_numpy())
        rel = backtest.signal_reliability(fr["raw"], fwd, h, start=fr["train_start"], end=fr[end_key] - h)
        base_up = rel["_base_up"]
        for sid, sides in ((k, v) for k, v in rel.items() if not k.startswith("_")):
            for side in ("bull", "bear"):
                st = sides[side]
                if not st["n"]:
                    continue
                expected = base_up if side == "bull" else 1 - base_up
                for m in (fr["market"], "global"):
                    a = acc[m][sid][side]
                    a["n"] += st["n"]
                    a["hits"] += st["hit_rate"] * st["n"]
                    a["exp"] += expected * st["n"]
    out: Dict[str, Any] = {}
    for m, sids in acc.items():
        out[m] = {}
        for sid, sides in sids.items():
            out[m][sid] = {side: {"n": int(a["n"]), "hit_rate": round(a["hits"] / a["n"], 5),
                                  "edge": round((a["hits"] - a["exp"]) / a["n"], 5)}
                           for side, a in sides.items() if a["n"] >= 20}
    return out


def regime_edges(frames: Dict[str, Dict[str, Any]], h: int, global_edges: Dict[str, Any],
                 end_key: str) -> Dict[str, Any]:
    return {r: regime.shrink(pooled_edges(frames, h, end_key, r)["global"], global_edges, h, KINDS)
            for r in regime.REGIMES}


def raw_totals(fr: Dict[str, Any], h: int, prior: Dict[str, Any], end_key: str,
               reg: Optional[Dict[str, Any]] = None) -> pd.Series:
    fwd = backtest.forward_returns(fr["ind"]["Close"], h)
    rel = backtest.signal_reliability(fr["raw"], fwd, h, start=fr["train_start"], end=fr[end_key] - h, prior=prior)
    contrib = scoring.contributions(fr["active"], rel, fr["regime"] if reg else None, reg)
    return scoring.raw_scores(contrib)["total"]


def _auc(y: np.ndarray, s: np.ndarray) -> Optional[float]:
    from sklearn.metrics import roc_auc_score
    return float(roc_auc_score(y, s)) if len(np.unique(y)) == 2 else None


def select_regime(frames: Dict[str, Dict[str, Any]], h: int) -> Dict[str, Any]:
    """Fit on PRIOR_START..SELECT_END; compare global vs regime scoring on SELECT_END..PRIOR_END."""
    g = pooled_edges(frames, h, "select_end")["global"]
    reg = regime_edges(frames, h, g, "select_end")
    ys, sg, sr = [], [], []
    for fr in frames.values():
        a, b = fr["select_end"], fr["eval_start"] - h
        if b - a < 60 or fr["train_start"] >= a:
            continue
        fwd = backtest.forward_returns(fr["ind"]["Close"], h).iloc[a:b]
        tg = raw_totals(fr, h, g, "select_end").iloc[a:b]
        tr = raw_totals(fr, h, g, "select_end", reg).iloc[a:b]
        ok = fwd.notna().to_numpy()
        ys.append((fwd.to_numpy()[ok] > 0).astype(int))
        sg.append(tg.to_numpy()[ok])
        sr.append(tr.to_numpy()[ok])
    y, s_g, s_r = np.concatenate(ys), np.concatenate(sg), np.concatenate(sr)
    auc_g, auc_r = _auc(y, s_g), _auc(y, s_r)
    adopted = bool(auc_g is not None and auc_r is not None and auc_r > auc_g + AUC_MARGIN)
    return {"adopted": adopted, "auc_global": auc_g, "auc_regime": auc_r, "samples": int(len(y)),
            "fit": [PRIOR_START, SELECT_END], "test": [SELECT_END, PRIOR_END], "margin": AUC_MARGIN}


def plan_grid(frames: Dict[str, Dict[str, Any]], points: Dict[str, pd.Series], h: int,
              default_mult: float) -> Dict[str, Any]:
    """Pick the trade-plan rules the same way regime scoring is picked: rank the grid on
    PRIOR_START..SELECT_END, then keep the winner only if it also beats the default rules on
    SELECT_END..PRIOR_END (R per trade and R per year). Report both on EVAL_START..today."""
    max_hold = 2 * h
    buy, cost = config.BUY_THRESHOLD, config.COST_PER_SIDE

    def run(m: float, tr: Optional[float], period: str) -> Dict[str, Any]:
        trades: List[Dict[str, Any]] = []
        years = 0.0
        for sym, fr in frames.items():
            idx = fr["ind"].index
            a, b = {"fit": (fr["train_start"], fr["select_end"] - max_hold),
                    "validate": (fr["select_end"], fr["eval_start"] - max_hold),
                    "train": (fr["train_start"], fr["eval_start"] - max_hold),
                    "oos": (fr["eval_start"], len(idx) - 1)}[period]
            a = max(a, fr["train_start"])
            if b - a < 60:
                continue
            trades += plan_sim.simulate(fr["ind"], points[sym], buy, m, tr, max_hold, cost, start=a,
                                        end=None if period == "oos" else b)
            years += plan_sim.years_between(idx, a, b)
        return plan_sim.stats(trades, years)

    keys = ("trades", "win_rate", "avg_r", "r_per_year", "avg_bars", "profit_factor")
    grid = []
    for m in plan_sim.STOP_GRID:
        for tr in plan_sim.TARGET_GRID:
            st = run(m, tr, "fit")
            grid.append({"stop_mult": m, "target_r": tr, **{k: st.get(k) for k in keys}})
    eligible = [g for g in grid if (g["trades"] or 0) >= MIN_PLAN_TRADES and (g["r_per_year"] or 0) > 0]
    best = max(eligible, key=lambda g: g["r_per_year"]) if eligible else None
    default = {"stop_mult": default_mult, "target_r": 2.5, "max_hold": max_hold}
    val_default = run(default_mult, 2.5, "validate")
    val_best = run(best["stop_mult"], best["target_r"], "validate") if best else None
    adopted = bool(best and val_best.get("trades") and
                   (val_best.get("avg_r") or -9) > (val_default.get("avg_r") or 0) and
                   (val_best.get("r_per_year") or -9) > (val_default.get("r_per_year") or 0))
    params = ({"stop_mult": best["stop_mult"], "target_r": best["target_r"], "max_hold": max_hold}
              if adopted else dict(default))
    params["trail_mult"] = plan_sim.TRAIL_MULT
    return {
        "params": params, "default_params": default, "rules": plan_sim.describe(params),
        "selection": {"adopted": adopted, "candidate": {k: best[k] for k in ("stop_mult", "target_r")} if best else None,
                      "validate_candidate": val_best, "validate_default": val_default,
                      "fit": [PRIOR_START, SELECT_END], "validate": [SELECT_END, PRIOR_END]},
        "train": run(params["stop_mult"], params["target_r"], "train"),
        "oos": run(params["stop_mult"], params["target_r"], "oos"),
        "default_train": run(default_mult, 2.5, "train"),
        "default_oos": run(default_mult, 2.5, "oos"),
        "grid": grid,
        "period_train": [PRIOR_START, PRIOR_END], "period_oos": [PRIOR_END, None],
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Calibrate signal edges, score scale and trade-plan rules")
    ap.add_argument("--no-delivery-download", action="store_true", help="use only cached NSE delivery files")
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args(argv)

    t0 = time.time()
    bk = baskets()
    log(f"basket: {len(bk['india'])} India (Nifty 200) + {len(bk['us'])} US")
    delivery = load_delivery(bk["india"], not a.no_delivery_download)
    frames = load_frames(bk, delivery, a.workers)
    markets = sorted({f["market"] for f in frames.values()}) + ["global"]
    out: Dict[str, Any] = {"priors": {}, "scale": {}, "track_record": {}, "plan": {}}
    regime_meta: Dict[str, Any] = {}
    for hk, hz in config.HORIZONS.items():
        h = hz["days"]
        log(f"[{hk}] pooled edges ...")
        pri = pooled_edges(frames, h)
        prior = pri["global"]
        log(f"[{hk}] regime selection ...")
        sel = select_regime(frames, h)
        regime_meta[hk] = sel
        log(f"[{hk}]   AUC global {sel['auc_global']:.4f} vs regime {sel['auc_regime']:.4f} -> "
            f"{'regime' if sel['adopted'] else 'global'} scoring")
        reg = regime_edges(frames, h, prior, "eval_start")
        pri["regime"] = reg
        out["priors"][hk] = pri
        use_reg = reg if sel["adopted"] else None

        # Score scale from the training period only.
        train_raw, scored = [], {}
        for sym, fr in frames.items():
            raw = raw_totals(fr, h, prior, "eval_start", use_reg)
            train_raw.append(raw.iloc[fr["train_start"]:fr["eval_start"] - h])
            scored[sym] = raw
        knots = scoring.knots_from(pd.concat(train_raw))
        out["scale"][hk] = [float(k) for k in knots]
        points = {sym: scoring.to_points(raw, knots) for sym, raw in scored.items()}

        # Out-of-sample replay of the verdicts.
        rows: List[pd.DataFrame] = []
        sims: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for sym, fr in frames.items():
            close = fr["ind"]["Close"]
            n, start = len(close), fr["eval_start"]
            if n - h - start < 60:
                continue
            pts = points[sym]
            fwd = backtest.forward_returns(close, h)
            seg = slice(start, n - h)
            rows.append(pd.DataFrame({"market": fr["market"], "symbol": sym,
                                      "score": pts.iloc[seg].to_numpy(), "fwd": fwd.iloc[seg].to_numpy()}))
            sim = backtest.follow_verdicts(pts, close, start, config.BUY_THRESHOLD, config.COST_PER_SIDE)
            sim.pop("curve")
            for m in (fr["market"], "global"):
                sims[m].append(sim)
        allrows = pd.concat(rows, ignore_index=True)
        tr: Dict[str, Any] = {}
        for m in markets:
            d = allrows if m == "global" else allrows[allrows["market"] == m]
            if not d.empty:
                tr[m] = summarize(d, sims[m])
        out["track_record"][hk] = tr
        for m in markets:
            g = tr[m]
            log(f"[{hk}/{m}] AUC={g['auc']:.3f} base_up={g['base_up_rate']:.3f} buy={g['buy']} sell={g['sell']}")

        log(f"[{hk}] trade-plan grid ...")
        pl = plan_grid(frames, points, h, float(hz["atr_mult"]))
        out["plan"][hk] = pl
        p, o, d = pl["params"], pl["oos"], pl["default_oos"]
        sel = pl["selection"]
        if sel["candidate"] is None:
            log(f"[{hk}]   no stop/target pair had positive R/yr on 2014-20 -> default kept")
        else:
            log(f"[{hk}]   grid winner 2014-20 {sel['candidate']}; 2021-24 R/trade "
                f"{(sel['validate_candidate'] or {}).get('avg_r', 0):+.3f} vs default "
                f"{sel['validate_default'].get('avg_r', 0):+.3f} -> {'adopted' if sel['adopted'] else 'default kept'}")
        log(f"[{hk}]   using {pl['rules']}; out of sample {o.get('trades')} trades, "
            f"{o.get('avg_r', 0):+.3f} R/trade, {o.get('r_per_year', 0):+.2f} R/yr "
            f"(default: {d.get('avg_r', 0):+.3f} R/trade, {d.get('r_per_year', 0):+.2f} R/yr)")

    any_ind = next(iter(frames.values()))["ind"]
    out["meta"] = {
        "created": datetime.now().strftime("%Y-%m-%d"),
        "prior_start": PRIOR_START, "prior_end": PRIOR_END, "select_end": SELECT_END,
        "eval_start": (pd.Timestamp(PRIOR_END) + pd.Timedelta(days=1)).strftime("%Y-%m-%d"),
        "eval_end": any_ind.index[-1].strftime("%Y-%m-%d"),
        "tickers": {m: [s for s in t if s in frames] for m, t in bk.items()},
        "basket": {"india": "Nifty 200 (current members)", "us": "50 US large caps"},
        "thresholds": {"buy": config.BUY_THRESHOLD, "strong": config.STRONG_THRESHOLD},
        "knot_quantiles": scoring.KNOT_QUANTILES, "knot_points": scoring.KNOT_POINTS,
        "regime_scoring": regime_meta,
        "delivery": {"symbols": int(delivery.shape[1]),
                     "first": delivery.index[0].strftime("%Y-%m-%d") if len(delivery) else None},
        "signals": len(signals.META),
    }
    tmp = priors.PRIORS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(engine_clean(out), f, indent=1)
    os.replace(tmp, priors.PRIORS_PATH)
    log(f"wrote {priors.PRIORS_PATH} in {time.time() - t0:.0f}s")
    return 0


def engine_clean(obj: Any) -> Any:
    from .engine import clean
    return clean(obj)


def _hit(d: pd.DataFrame, up: bool) -> Dict[str, Any]:
    if d.empty:
        return {"n": 0, "hit_rate": None, "avg_return": None}
    return {"n": int(len(d)), "hit_rate": round(float(((d["fwd"] > 0) if up else (d["fwd"] < 0)).mean()), 4),
            "avg_return": round(float(d["fwd"].mean()), 5)}


def summarize(d: pd.DataFrame, sims: List[Dict[str, Any]]) -> Dict[str, Any]:
    buy_t, strong_t = config.BUY_THRESHOLD, config.STRONG_THRESHOLD
    d = d.dropna(subset=["score", "fwd"])
    action = d["score"].map(lambda s: scoring.verdict(s, buy_t, strong_t))
    buckets = []
    for name, direction in BUCKETS:
        sub = d[action == name]
        stats = _hit(sub, direction >= 0)
        buckets.append({"action": name, "direction": direction, **stats})
    y = (d["fwd"] > 0).astype(int)
    return {
        "symbols": int(d["symbol"].nunique()),
        "samples": int(len(d)),
        "auc": round(_auc(y.to_numpy(), d["score"].to_numpy()) or 0.5, 4),
        "base_up_rate": round(float(y.mean()), 4),
        "buy": _hit(d[d["score"] >= buy_t], True),
        "sell": _hit(d[d["score"] <= -buy_t], False),
        "buckets": buckets,
        "strategy": {
            "avg_return": float(np.mean([s["strategy_return"] for s in sims])),
            "avg_buy_hold": float(np.mean([s["buy_hold_return"] for s in sims])),
            "beat_share": float(np.mean([s["strategy_return"] > s["buy_hold_return"] for s in sims])),
            "avg_max_drawdown": float(np.mean([s["max_drawdown"] for s in sims])),
            "avg_buy_hold_max_drawdown": float(np.mean([s["buy_hold_max_drawdown"] for s in sims])),
            "avg_time_in_market": float(np.mean([s["time_in_market"] for s in sims])),
        },
    }


if __name__ == "__main__":
    sys.exit(main())
