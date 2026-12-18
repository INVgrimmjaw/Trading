"""Gradient-boosted classifier: P(price higher after `horizon` days).

Validated walk-forward (TimeSeriesSplit with a gap of `horizon` bars, so a test
label never overlaps a training label). Its weight in the final score scales with
the measured out-of-sample AUC: a model with no skill on this stock gets zero say.
"""
import warnings
from typing import Any, Dict, Optional

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import TimeSeriesSplit

from .backtest import forward_returns


def build_features(ind: pd.DataFrame, raw: pd.DataFrame) -> pd.DataFrame:
    c = ind["Close"]
    f = pd.DataFrame(index=ind.index)
    f["rsi"] = ind["rsi"]
    f["macd_hist_atr"] = ind["macd_hist"] / ind["atr"]
    for n in (20, 50, 200):
        f[f"dist_sma{n}"] = c / ind[f"sma{n}"] - 1
    f["bb_pctb"] = ind["bb_pctb"]
    f["bb_width"] = ind["bb_width"]
    f["adx"] = ind["adx"]
    f["di_diff"] = ind["pdi"] - ind["mdi"]
    f["stoch_k"] = ind["stoch_k"]
    f["vol_ratio_log"] = np.log(ind["vol_ratio"].replace(0, np.nan))
    for col in ("ret1", "ret5", "ret20", "ret63", "volatility20"):
        f[col] = ind[col]
    f["atr_pct"] = ind["atr"] / c
    f["dist_hh55"] = c / ind["hh55_prev"] - 1
    f["dist_ll55"] = c / ind["ll55_prev"] - 1
    f["st_dir"] = ind["st_dir"]
    for col in raw.columns:
        f[f"sig_{col}"] = raw[col]
    return f.replace([np.inf, -np.inf], np.nan)


def _model() -> HistGradientBoostingClassifier:
    # Heavily regularised: ~1,000 overlapping daily samples overfit easily.
    return HistGradientBoostingClassifier(
        max_iter=80, learning_rate=0.05, max_depth=3, min_samples_leaf=80, max_bins=64,
        l2_regularization=2.0, early_stopping=False, random_state=0)


def run(ind: pd.DataFrame, raw: pd.DataFrame, horizon: int, warmup: int = 60) -> Optional[Dict[str, Any]]:
    X = build_features(ind, raw)
    fwd = forward_returns(ind["Close"], horizon)
    labeled = fwd.notna() & (np.arange(len(X)) >= warmup)
    Xl, yl = X[labeled], (fwd[labeled] > 0).astype(int)
    if len(Xl) < 400 or yl.nunique() < 2:
        return None

    oof = pd.Series(np.nan, index=Xl.index)
    accs, bases = [], []
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for tr, te in TimeSeriesSplit(n_splits=5, gap=horizon).split(Xl):
            ytr, yte = yl.iloc[tr], yl.iloc[te]
            if ytr.nunique() < 2:
                continue
            m = _model().fit(Xl.iloc[tr], ytr)
            p = m.predict_proba(Xl.iloc[te])[:, 1]
            oof.iloc[te] = p
            accs.append(float(((p > 0.5).astype(int) == yte).mean()))
            majority = int(ytr.mean() >= 0.5)
            bases.append(float((yte == majority).mean()))

        mask = oof.notna()
        if mask.sum() < 100 or not accs:
            return None
        y_oof, p_oof = yl[mask], oof[mask]
        auc = float(roc_auc_score(y_oof, p_oof)) if y_oof.nunique() == 2 else 0.5
        confident = (p_oof - 0.5).abs() >= 0.1
        conf_acc = float(((p_oof[confident] > 0.5).astype(int) == y_oof[confident]).mean()) if confident.any() else None

        final = _model().fit(Xl, yl)
        prob = float(final.predict_proba(X.iloc[[-1]])[:, 1][0])

    # Per-stock CV AUC of 0.53 happens by luck; only clearly better than chance counts.
    skill = float(np.clip((auc - 0.55) / 0.05, 0, 1))
    return {
        "probability_up": prob,
        "score": float(np.clip((prob - 0.5) * 4, -1, 1)),
        "auc": auc,
        "accuracy": float(np.mean(accs)),
        "baseline_accuracy": float(np.mean(bases)),
        "confident_accuracy": conf_acc,
        "confident_share": float(confident.mean()),
        "skill": skill,
        "samples": int(len(Xl)),
        "folds": len(accs),
        "horizon_days": horizon,
    }
