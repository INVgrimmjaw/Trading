"""Entry zone, stop-loss, targets and triggers from price structure and volatility.

Stops go just beyond a real support/resistance level when one sits a sensible
distance away (1 to atr_mult+1 ATR); otherwise they fall back to a volatility
stop of atr_mult x ATR. Targets are multiples of the risk (R) pulled in to sit
just in front of the next resistance/support, where moves tend to stall.
"""
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd


def _rules_text(p: Dict[str, Any]) -> str:
    tgt = f"take profit at {p['target_r']:g}R" if p.get("target_r") else "no fixed target"
    return (f"Stop {p['stop_mult']:g} x ATR below entry, {tgt}, trail at the 22-day high minus 3 ATR, "
            f"exit after {p['max_hold']} trading days")


def _levels(ind: pd.DataFrame, structure_levels: Dict[str, List[Dict[str, Any]]]):
    row = ind.iloc[-1]
    price = float(row.Close)
    def label(kind: str, touches: int) -> str:
        if touches >= 2:
            return f"{kind} ({touches} touches)"
        return "swing low" if kind == "support" else "swing high"

    sup: List[Dict[str, Any]] = [
        {"price": lv["price"], "touches": lv["touches"], "label": label("support", lv["touches"])}
        for lv in structure_levels["support"]]
    res: List[Dict[str, Any]] = [
        {"price": lv["price"], "touches": lv["touches"], "label": label("resistance", lv["touches"])}
        for lv in structure_levels["resistance"]]
    for col, label in (("ema20", "EMA20"), ("sma50", "SMA50"), ("sma200", "SMA200"),
                       ("low52w", "52-week low"), ("high52w", "52-week high")):
        v = row.get(col)
        if v is None or np.isnan(v):
            continue
        item = {"price": float(v), "touches": 0, "label": label}
        if v < price * 0.999:
            sup.append(item)
        elif v > price * 1.001:
            res.append(item)
    sup.sort(key=lambda x: -x["price"])
    res.sort(key=lambda x: x["price"])
    return sup, res


def _side_plan(long: bool, price: float, atr: float, mult: float, sup, res, breakout: bool,
               target_mults=(1.5, 2.5, 4.0), tested_r: Optional[float] = None) -> Dict[str, Any]:
    sgn = 1 if long else -1
    near = sup if long else res   # levels that protect the trade (stop side)
    far = res if long else sup    # levels that cap the trade (target side)
    notes: List[str] = []

    # Entry zone: on a breakout take it now; otherwise wait for a small pullback
    # towards the nearest level, but no deeper than 1 ATR.
    if breakout:
        z_near, z_far = price - sgn * 0.25 * atr, price
        notes.append("Breakout in progress: entry near the current price is acceptable.")
    else:
        pull = next((lv for lv in near if abs(price - lv["price"]) <= 1.5 * atr), None)
        limit = price - sgn * 1.0 * atr
        if pull:
            z_near = max(limit, pull["price"] + 0.1 * atr) if long else min(limit, pull["price"] - 0.1 * atr)
        else:
            z_near = price - sgn * 0.5 * atr
        # A level right at the current price would put the zone on the wrong side of it.
        z_near = min(z_near, price - 0.25 * atr) if long else max(z_near, price + 0.25 * atr)
        z_far = price
    entry = (z_near + z_far) / 2

    # Stop-loss
    struct = next((lv for lv in near
                   if (lv["price"] < z_near - 0.1 * atr if long else lv["price"] > z_near + 0.1 * atr)
                   and lv["touches"] >= 1), None)
    if struct is None:
        struct = next((lv for lv in near if (lv["price"] < z_near if long else lv["price"] > z_near)), None)
    atr_stop = entry - sgn * mult * atr
    stop, basis = atr_stop, f"{mult:g} x ATR ({atr:.2f}) from entry"
    if struct:
        s_stop = struct["price"] - sgn * 0.25 * atr
        dist = abs(entry - s_stop)
        if 1.0 * atr <= dist <= (mult + 1) * atr:
            stop, basis = s_stop, f"just {'below' if long else 'above'} {struct['label']} at {struct['price']:.2f}"
        elif dist < 1.0 * atr:
            # A stop inside normal daily noise gets hit randomly; give it 1.5 ATR.
            stop = entry - sgn * 1.5 * atr
            basis = (f"1.5 x ATR {'below' if long else 'above'} entry ({struct['label']} at "
                     f"{struct['price']:.2f} is too close to use)")
    risk = abs(entry - stop)

    # Targets
    blockers = [lv for lv in far if (lv["price"] - entry) * sgn > 0.5 * atr]
    targets = []
    prev = entry
    for mult_r in target_mults:
        t = entry + sgn * mult_r * risk
        reason = f"{mult_r:g}R" + (" (tested target)" if tested_r and abs(mult_r - tested_r) < 1e-9 else "")
        for lv in blockers:
            lvl = lv["price"] - sgn * 0.1 * atr
            beyond_prev = (lvl - prev) * sgn > 0.5 * risk
            within = (t - lvl) * sgn >= 0 and abs(lvl - entry) >= 1.2 * risk
            if beyond_prev and within:
                t, reason = lvl, f"just before {lv['label']} at {lv['price']:.2f}"
                break
        targets.append({"price": float(t), "rr": float(abs(t - entry) / risk) if risk else None, "basis": reason})
        prev = t
    first_block = blockers[0] if blockers else None
    if first_block and abs(first_block["price"] - entry) < 1.0 * risk:
        lbl = first_block["label"]
        notes.append(f"{lbl[0].upper() + lbl[1:]} at {first_block['price']:.2f} is less than 1R away and "
                     f"may cap the move. Safer to enter after price closes beyond it.")

    return {
        "direction": "long" if long else "short",
        "entry_zone": [float(min(z_near, z_far)), float(max(z_near, z_far))],
        "entry": float(entry),
        "stop_loss": float(stop),
        "stop_basis": basis,
        "risk_per_share": float(risk),
        "risk_pct": float(risk / entry) if entry else None,
        "targets": targets,
        "notes": notes,
    }


def build(ind: pd.DataFrame, structure: Dict[str, Any], action: str, horizon: Dict[str, Any],
          breakout_up: bool, breakout_down: bool, params: Optional[Dict[str, Any]] = None,
          calibrated: bool = False) -> Dict[str, Any]:
    """`params` are the long-side plan rules (stop_mult, target_r, max_hold) chosen by calibration."""
    row = ind.iloc[-1]
    price, atr = float(row.Close), float(row.atr)
    params = params or {"stop_mult": float(horizon["atr_mult"]), "target_r": 2.5, "max_hold": 2 * horizon["days"]}
    mult = float(params["stop_mult"])
    tested_r = params.get("target_r") if calibrated else None
    sup, res = _levels(ind, structure["levels"])

    # A calibrated target comes first, then wider levels for taking partial profits.
    mults = [1.5, 2.5, 4.0]
    if tested_r:
        mults = sorted({tested_r, tested_r + 1.0, max(4.0, tested_r + 2.0)})
    long_plan = _side_plan(True, price, atr, mult, sup, res, breakout_up, mults, tested_r)
    short_plan = _side_plan(False, price, atr, float(horizon["atr_mult"]), sup, res, breakout_down)
    if calibrated and not params.get("target_r"):
        long_plan["notes"].append("Tested rule: no fixed profit target; exit on the trailing stop "
                                  "(22-day high minus 3 ATR) or after the time limit. Targets below are "
                                  "reference levels for partial profits.")

    swing_res = next((lv for lv in res if lv["touches"] >= 1), None)
    swing_sup = next((lv for lv in sup if lv["touches"] >= 1), None)
    buy_lvl = swing_res or {"price": float(row.hh22), "label": "22-day high"}
    sell_lvl = swing_sup or {"price": float(row.ll22), "label": "22-day low"}
    triggers = {
        "buy": {"price": float(buy_lvl["price"]),
                "text": f"Daily close above {buy_lvl['price']:.2f} ({buy_lvl['label']}) on above-average volume"},
        "sell": {"price": float(sell_lvl["price"]),
                 "text": f"Daily close below {sell_lvl['price']:.2f} ({sell_lvl['label']})"},
    }
    for p in structure.get("pending", []):
        side = "buy" if p["direction"] >= 0 else "sell"
        triggers.setdefault("patterns", []).append({"side": side, "price": p.get("trigger"), "text": p["detail"],
                                                    "name": p["name"]})

    trail_long = float(row.hh22 - 3 * atr)
    trail_short = float(row.ll22 + 3 * atr)
    protect = swing_sup["price"] - 0.25 * atr if swing_sup else price - mult * atr

    if "BUY" in action:
        bias = "long"
        if trail_long < price:
            holding = (f"Hold. Keep your stop at {max(trail_long, long_plan['stop_loss']):.2f} and raise it as price "
                       f"rises (highest high of 22 days minus 3 ATR).")
        else:
            # Price already sits below the chandelier level after a recent drop.
            holding = (f"Hold with a stop at {long_plan['stop_loss']:.2f}. Price is below its 22-day trailing level "
                       f"({trail_long:.2f}), so start trailing only once it recovers above that.")
    elif "SELL" in action:
        bias = "short"
        holding = (f"Consider exiting or reducing. If you keep the position, tighten your stop to "
                   f"{max(protect, price - 1.0 * atr):.2f}. A {triggers['sell']['text'].lower()} confirms weakness.")
    else:
        bias = "wait"
        holding = (f"Hold with a stop near {protect:.2f}. Add only after a "
                   f"{triggers['buy']['text'].lower()}.")

    return {
        "bias": bias,
        "price": price,
        "atr": atr,
        "atr_pct": atr / price,
        "long": long_plan,
        "short": short_plan,
        "triggers": triggers,
        "trailing_stop": {"long": trail_long, "short": trail_short},
        "holding_advice": holding,
        "rules": {**params, "calibrated": calibrated, "text": _rules_text(params)},
        "supports": [{**lv, "price": float(lv["price"])} for lv in sup[:5]],
        "resistances": [{**lv, "price": float(lv["price"])} for lv in res[:5]],
    }
