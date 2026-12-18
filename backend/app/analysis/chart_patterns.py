"""Chart-pattern and price-structure detection.

Swing pivots are only "known" `right` bars after they happen (a swing high needs
lower highs after it). The scan walks forward bar by bar and, at each bar t, uses
only pivots confirmed by t. The resulting signal series can therefore be
backtested honestly: nothing at bar t depends on bars after t.
"""
from dataclasses import dataclass
from typing import Any, Dict, List, Tuple

import numpy as np
import pandas as pd


@dataclass
class Pivot:
    idx: int
    confirm: int
    price: float


def find_pivots(high: np.ndarray, low: np.ndarray, left: int, right: int) -> Tuple[List[Pivot], List[Pivot]]:
    highs, lows = [], []
    n = len(high)
    for i in range(left, n - right):
        if high[i] >= high[i - left:i].max() and high[i] > high[i + 1:i + right + 1].max():
            highs.append(Pivot(i, i + right, float(high[i])))
        if low[i] <= low[i - left:i].min() and low[i] < low[i + 1:i + right + 1].min():
            lows.append(Pivot(i, i + right, float(low[i])))
    return highs, lows


def cluster_levels(pivots: List[Pivot], tol: float) -> List[Dict[str, Any]]:
    """Group pivot prices that sit within `tol` of each other into S/R levels."""
    levels: List[Dict[str, Any]] = []
    total = 0.0
    for p in sorted(pivots, key=lambda q: q.price):
        if levels and abs(p.price - levels[-1]["price"]) <= tol:
            lv = levels[-1]
            total += p.price
            lv["touches"] += 1
            lv["price"] = total / lv["touches"]
            lv["last_idx"] = max(lv["last_idx"], p.idx)
        else:
            total = p.price
            levels.append({"price": p.price, "touches": 1, "last_idx": p.idx})
    return levels


SIGNAL_COLUMNS = ["market_structure", "sr_bounce", "double_pattern", "head_shoulders",
                  "triangle_bias", "triangle_breakout", "rsi_divergence"]


def analyze_structure(ind: pd.DataFrame) -> Dict[str, Any]:
    o = ind["Open"].to_numpy(float)
    h = ind["High"].to_numpy(float)
    l = ind["Low"].to_numpy(float)
    c = ind["Close"].to_numpy(float)
    atr = ind["atr"].to_numpy(float)
    rsi = ind["rsi"].to_numpy(float)
    n = len(c)

    maj_h, maj_l = find_pivots(h, l, 5, 5)
    min_h, min_l = find_pivots(h, l, 3, 3)
    maj_h.sort(key=lambda p: p.confirm)
    maj_l.sort(key=lambda p: p.confirm)
    min_h.sort(key=lambda p: p.confirm)
    min_l.sort(key=lambda p: p.confirm)

    sig = {k: np.zeros(n) for k in SIGNAL_COLUMNS}
    events: List[Dict[str, Any]] = []
    pending: List[Dict[str, Any]] = []
    trendlines: List[Dict[str, Any]] = []
    fired = set()

    ph: List[Pivot] = []
    pl: List[Pivot] = []
    mh: List[Pivot] = []
    ml: List[Pivot] = []
    ih = il = jh = jl = 0

    def event(t: int, key: Any, col: str, direction: float, name: str, detail: str) -> None:
        if key in fired:
            return
        fired.add(key)
        sig[col][t] = direction
        events.append({"idx": t, "name": name, "direction": int(np.sign(direction)),
                       "kind": "chart", "detail": detail})

    for t in range(n):
        new_minor_high = new_minor_low = None
        while ih < len(maj_h) and maj_h[ih].confirm <= t:
            ph.append(maj_h[ih]); ih += 1
        while il < len(maj_l) and maj_l[il].confirm <= t:
            pl.append(maj_l[il]); il += 1
        while jh < len(min_h) and min_h[jh].confirm <= t:
            mh.append(min_h[jh]); new_minor_high = min_h[jh]; jh += 1
        while jl < len(min_l) and min_l[jl].confirm <= t:
            ml.append(min_l[jl]); new_minor_low = min_l[jl]; jl += 1

        a = atr[t]
        if t < 1 or np.isnan(a) or a <= 0:
            continue
        price = c[t]
        last = t == n - 1

        # 1. Market structure: higher highs + higher lows = uptrend.
        if len(ph) >= 2 and len(pl) >= 2:
            hh = ph[-1].price > ph[-2].price
            hl = pl[-1].price > pl[-2].price
            st = 1.0 if (hh and hl) else (-1.0 if (not hh and not hl) else 0.0)
            if st > 0 and price < pl[-1].price:
                st = -0.5  # break of structure
            elif st < 0 and price > ph[-1].price:
                st = 0.5
            sig["market_structure"][t] = st

        # 2. Support / resistance bounce.
        tol = max(0.5 * a, 0.01 * price)
        recent = [p for p in ph if p.idx >= t - 250] + [p for p in pl if p.idx >= t - 250]
        strong = [lv for lv in cluster_levels(recent, tol) if lv["touches"] >= 2]
        rng = h[t] - l[t]
        if strong and rng > 0:
            below = [lv for lv in strong if lv["price"] < price]
            above = [lv for lv in strong if lv["price"] > price]
            if below:
                s = max(below, key=lambda lv: lv["price"])
                if l[t] <= s["price"] + 0.25 * a and c[t] > o[t] and (c[t] - l[t]) >= 0.6 * rng:
                    sig["sr_bounce"][t] = min(1.0, 0.55 + 0.15 * s["touches"])
                    if last or t >= n - 60:
                        events.append({"idx": t, "name": "Support bounce", "direction": 1, "kind": "chart",
                                       "detail": f"Bounced off support {s['price']:.2f} ({s['touches']} touches)"})
            if above:
                r = min(above, key=lambda lv: lv["price"])
                if h[t] >= r["price"] - 0.25 * a and c[t] < o[t] and (h[t] - c[t]) >= 0.6 * rng:
                    sig["sr_bounce"][t] = -min(1.0, 0.55 + 0.15 * r["touches"])
                    if last or t >= n - 60:
                        events.append({"idx": t, "name": "Resistance rejection", "direction": -1, "kind": "chart",
                                       "detail": f"Rejected at resistance {r['price']:.2f} ({r['touches']} touches)"})

        # 3. Double bottom / double top (neckline break confirms).
        for lows_side in (True, False):
            pv = pl if lows_side else ph
            if len(pv) < 2:
                continue
            p1, p2 = pv[-2], pv[-1]
            if p2.idx - p1.idx < 8 or t - p2.idx > 40:
                continue
            tol2 = max(0.75 * a, 0.02 * p1.price)
            if abs(p1.price - p2.price) > tol2:
                continue
            if lows_side:
                neck = float(h[p1.idx:p2.idx + 1].max())
                extreme = min(p1.price, p2.price)
                if neck - extreme < 2 * a or c[p2.idx:t + 1].min() < extreme - 0.5 * a:
                    continue
                if c[t] > neck >= c[t - 1]:
                    event(t, ("DB", p1.idx, p2.idx), "double_pattern", 1.0, "Double bottom breakout",
                          f"Two lows near {extreme:.2f}; closed above neckline {neck:.2f}")
                elif last and c[t] <= neck and ("DB", p1.idx, p2.idx) not in fired:
                    pending.append({"name": "Double bottom forming", "direction": 1,
                                    "detail": f"Lows near {extreme:.2f}. Confirms on a close above {neck:.2f}.",
                                    "trigger": neck})
            else:
                neck = float(l[p1.idx:p2.idx + 1].min())
                extreme = max(p1.price, p2.price)
                if extreme - neck < 2 * a or c[p2.idx:t + 1].max() > extreme + 0.5 * a:
                    continue
                if c[t] < neck <= c[t - 1]:
                    event(t, ("DT", p1.idx, p2.idx), "double_pattern", -1.0, "Double top breakdown",
                          f"Two highs near {extreme:.2f}; closed below neckline {neck:.2f}")
                elif last and c[t] >= neck and ("DT", p1.idx, p2.idx) not in fired:
                    pending.append({"name": "Double top forming", "direction": -1,
                                    "detail": f"Highs near {extreme:.2f}. Confirms on a close below {neck:.2f}.",
                                    "trigger": neck})

        # 4. Head & shoulders (tops) and inverse head & shoulders (bottoms).
        for top in (True, False):
            pv = ph if top else pl
            if len(pv) < 3:
                continue
            p1, p2, p3 = pv[-3], pv[-2], pv[-1]
            if t - p3.idx > 30:
                continue
            shoulder_tol = max(a, 0.03 * p2.price)
            if abs(p1.price - p3.price) > shoulder_tol:
                continue
            if top:
                if p2.price < max(p1.price, p3.price) + 0.5 * a:
                    continue
                t1 = p1.idx + int(np.argmin(l[p1.idx:p2.idx + 1]))
                t2 = p2.idx + int(np.argmin(l[p2.idx:p3.idx + 1]))
                y1, y2 = l[t1], l[t2]
            else:
                if p2.price > min(p1.price, p3.price) - 0.5 * a:
                    continue
                t1 = p1.idx + int(np.argmax(h[p1.idx:p2.idx + 1]))
                t2 = p2.idx + int(np.argmax(h[p2.idx:p3.idx + 1]))
                y1, y2 = h[t1], h[t2]
            if t2 == t1:
                continue
            slope = (y2 - y1) / (t2 - t1)
            neck_t = y1 + slope * (t - t1)
            neck_prev = neck_t - slope
            key = ("HS" if top else "IHS", p1.idx, p2.idx, p3.idx)
            if top and c[t] < neck_t and c[t - 1] >= neck_prev:
                event(t, key, "head_shoulders", -1.0, "Head & shoulders breakdown",
                      f"Head {p2.price:.2f}, shoulders {p1.price:.2f}/{p3.price:.2f}; broke neckline {neck_t:.2f}")
            elif not top and c[t] > neck_t and c[t - 1] <= neck_prev:
                event(t, key, "head_shoulders", 1.0, "Inverse head & shoulders breakout",
                      f"Head {p2.price:.2f}, shoulders {p1.price:.2f}/{p3.price:.2f}; broke neckline {neck_t:.2f}")
            elif last and key not in fired and ((top and c[t] >= neck_t) or (not top and c[t] <= neck_t)):
                pending.append({
                    "name": "Head & shoulders forming" if top else "Inverse head & shoulders forming",
                    "direction": -1 if top else 1,
                    "detail": f"Neckline near {neck_t:.2f}. Confirms on a close {'below' if top else 'above'} it.",
                    "trigger": float(neck_t)})

        # 5. Triangles from the last few swing points.
        rh = [p for p in ph if p.idx >= t - 80][-4:]
        rl = [p for p in pl if p.idx >= t - 80][-4:]
        if len(rh) >= 2 and len(rl) >= 2 and len(rh) + len(rl) >= 5:
            sh, bh = np.polyfit([p.idx for p in rh], [p.price for p in rh], 1)
            sl, bl = np.polyfit([p.idx for p in rl], [p.price for p in rl], 1)
            start = min(rh[0].idx, rl[0].idx)
            up_t, lo_t = sh * t + bh, sl * t + bl
            width_start = (sh * start + bh) - (sl * start + bl)
            width_t = up_t - lo_t
            if width_t > 0 and width_start > 0 and width_t < 0.85 * width_start:
                nsh, nsl, flat = sh / a, sl / a, 0.015
                kind, bias = None, 0.0
                if abs(nsh) < flat and nsl > flat:
                    kind, bias = "Ascending triangle", 0.6
                elif nsh < -flat and abs(nsl) < flat:
                    kind, bias = "Descending triangle", -0.6
                elif nsh < -flat and nsl > flat:
                    kind, bias = "Symmetrical triangle", 0.0
                if kind:
                    up_p, lo_p = up_t - sh, lo_t - sl
                    key = ("TRI", rh[0].idx, rl[0].idx)
                    if lo_t <= price <= up_t:
                        sig["triangle_bias"][t] = bias
                    if c[t] > up_t + 0.1 * a and c[t - 1] <= up_p:
                        event(t, key, "triangle_breakout", 1.0, f"{kind} breakout",
                              f"Closed above upper trendline {up_t:.2f}")
                    elif c[t] < lo_t - 0.1 * a and c[t - 1] >= lo_p:
                        event(t, key, "triangle_breakout", -1.0, f"{kind} breakdown",
                              f"Closed below lower trendline {lo_t:.2f}")
                    if last:
                        trendlines.append({"name": kind, "upper": [(start, sh * start + bh), (t, up_t)],
                                           "lower": [(start, sl * start + bl), (t, lo_t)]})
                        if lo_t <= price <= up_t:
                            pending.append({"name": f"{kind} forming", "direction": int(np.sign(bias)),
                                            "detail": f"Breakout above {up_t:.2f} is bullish, "
                                                      f"breakdown below {lo_t:.2f} is bearish.",
                                            "trigger": float(up_t if bias >= 0 else lo_t)})

        # 6. RSI divergence on newly confirmed minor swing points.
        if new_minor_low is not None:
            prev = [p for p in ml[:-1] if 5 <= new_minor_low.idx - p.idx <= 60]
            if prev:
                p0 = prev[-1]
                r0, r1 = rsi[p0.idx], rsi[new_minor_low.idx]
                if new_minor_low.price < p0.price and r1 > r0 + 3 and r0 < 40:
                    sig["rsi_divergence"][t] = 1.0
                    events.append({"idx": t, "name": "Bullish RSI divergence", "direction": 1, "kind": "chart",
                                   "detail": f"Price made a lower low but RSI rose ({r0:.0f} to {r1:.0f})"})
        if new_minor_high is not None:
            prev = [p for p in mh[:-1] if 5 <= new_minor_high.idx - p.idx <= 60]
            if prev:
                p0 = prev[-1]
                r0, r1 = rsi[p0.idx], rsi[new_minor_high.idx]
                if new_minor_high.price > p0.price and r1 < r0 - 3 and r0 > 60:
                    sig["rsi_divergence"][t] = -1.0
                    events.append({"idx": t, "name": "Bearish RSI divergence", "direction": -1, "kind": "chart",
                                   "detail": f"Price made a higher high but RSI fell ({r0:.0f} to {r1:.0f})"})

    # Support / resistance levels at the last bar, for the trade plan and chart.
    last_t = n - 1
    a = atr[last_t]
    price = c[last_t]
    recent = [p for p in ph if p.idx >= last_t - 250] + [p for p in pl if p.idx >= last_t - 250]
    levels = cluster_levels(recent, max(0.5 * a, 0.01 * price)) if not np.isnan(a) else []
    support = sorted([lv for lv in levels if lv["price"] < price], key=lambda lv: -lv["price"])
    resistance = sorted([lv for lv in levels if lv["price"] > price], key=lambda lv: lv["price"])

    return {
        "signals": pd.DataFrame(sig, index=ind.index),
        "events": events,
        "pending": pending,
        "levels": {"support": support, "resistance": resistance},
        "trendlines": trendlines,
        "pivots": {"highs": [(p.idx, p.price) for p in ph], "lows": [(p.idx, p.price) for p in pl]},
    }
