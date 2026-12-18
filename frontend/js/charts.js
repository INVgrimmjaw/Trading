// Price + RSI charts and the equity-curve chart (TradingView Lightweight Charts v4).
import { compact, cssVar, esc, num, price, withAlpha } from "./format.js";

const LW = window.LightweightCharts;

function theme() {
  return {
    surface: cssVar("--surface"), text: cssVar("--text"), text2: cssVar("--text-2"),
    grid: cssVar("--grid"), axis: cssVar("--axis"), bull: cssVar("--bull"), bear: cssVar("--bear"),
    ema20: cssVar("--s-ema20"), sma50: cssVar("--s-sma50"), sma200: cssVar("--s-sma200"), alt: cssVar("--s-alt"),
    font: cssVar("--font"),
  };
}

function baseOptions(t) {
  return {
    autoSize: true,
    layout: { background: { type: "solid", color: t.surface }, textColor: t.text2, fontFamily: t.font, fontSize: 11 },
    grid: { vertLines: { color: t.grid }, horzLines: { color: t.grid } },
    rightPriceScale: { borderColor: t.axis },
    timeScale: { borderColor: t.axis, rightOffset: 4 },
    crosshair: { mode: LW.CrosshairMode.Normal },
  };
}

let price_ = null;  // current price chart bundle, destroyed on re-render

export function destroyPriceChart() {
  if (!price_) return;
  price_.main.remove();
  price_.rsi.remove();
  price_ = null;
}

/**
 * opts: { ma, levels, plan, markers, planSide }
 */
export function renderPriceChart(data, opts) {
  destroyPriceChart();
  const t = theme();
  const el = document.getElementById("price-chart");
  const rsiEl = document.getElementById("rsi-chart");
  const legend = document.getElementById("price-legend");
  const rsiLegend = document.getElementById("rsi-legend");
  const c = data.chart;

  const main = LW.createChart(el, { ...baseOptions(t), timeScale: { ...baseOptions(t).timeScale, visible: false } });
  const candles = main.addCandlestickSeries({
    upColor: t.bull, downColor: t.bear, wickUpColor: t.bull, wickDownColor: t.bear, borderVisible: false,
    priceLineVisible: false,
  });
  candles.priceScale().applyOptions({ scaleMargins: { top: 0.1, bottom: 0.22 } });
  candles.setData(c.candles.map(({ time, open, high, low, close }) => ({ time, open, high, low, close })));

  const vol = main.addHistogramSeries({ priceScaleId: "vol", priceFormat: { type: "volume" }, lastValueVisible: false, priceLineVisible: false });
  main.priceScale("vol").applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
  vol.setData(c.candles.map((b) => ({ time: b.time, value: b.volume, color: withAlpha(b.close >= b.open ? t.bull : t.bear, 0.35) })));

  const maDefs = [["ema20", "EMA 20", t.ema20], ["sma50", "SMA 50", t.sma50], ["sma200", "SMA 200", t.sma200]];
  const maSeries = {};
  if (opts.ma) {
    for (const [key, , color] of maDefs) {
      const s = main.addLineSeries({ color, lineWidth: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
      s.setData(c[key]);
      maSeries[key] = s;
    }
  }

  for (const tl of c.trendlines || []) {
    for (const side of ["upper", "lower"]) {
      const s = main.addLineSeries({ color: t.text2, lineWidth: 1, lineStyle: LW.LineStyle.Dashed, priceLineVisible: false,
        lastValueVisible: false, crosshairMarkerVisible: false });
      const pts = tl[side].filter((p, i, arr) => i === 0 || p.time !== arr[i - 1].time);
      if (pts.length === 2) s.setData(pts);
    }
  }

  const plan = data.plan;
  if (opts.levels) {
    for (const lv of plan.supports.slice(0, 3)) {
      candles.createPriceLine({ price: lv.price, color: withAlpha(t.text2, 0.8), lineWidth: 1, lineStyle: LW.LineStyle.Dotted,
        axisLabelVisible: false, title: lv.touches >= 2 ? `S ×${lv.touches}` : (lv.touches ? "S" : lv.label) });
    }
    for (const lv of plan.resistances.slice(0, 3)) {
      candles.createPriceLine({ price: lv.price, color: withAlpha(t.text2, 0.8), lineWidth: 1, lineStyle: LW.LineStyle.Dotted,
        axisLabelVisible: false, title: lv.touches >= 2 ? `R ×${lv.touches}` : (lv.touches ? "R" : lv.label) });
    }
  }
  if (opts.plan) {
    const p = plan[opts.planSide];
    const good = opts.planSide === "long" ? t.bull : t.bear;
    const bad = opts.planSide === "long" ? t.bear : t.bull;
    candles.createPriceLine({ price: p.entry, color: t.text, lineWidth: 1, lineStyle: LW.LineStyle.Dashed, title: "Entry" });
    candles.createPriceLine({ price: p.stop_loss, color: bad, lineWidth: 2, lineStyle: LW.LineStyle.Solid, title: "Stop" });
    p.targets.forEach((tg, i) => candles.createPriceLine({ price: tg.price, color: good, lineWidth: 1, lineStyle: LW.LineStyle.Dashed, title: `T${i + 1}` }));
  }

  // Pattern markers. Chart patterns get a short label; candlesticks only an arrow
  // (their names appear in the legend when you hover that bar).
  const byDate = new Map();
  for (const p of data.patterns) {
    if (!byDate.has(p.date)) byDate.set(p.date, []);
    byDate.get(p.date).push(p);
  }
  if (opts.markers) {
    const markers = [];
    const firstTime = c.candles[0]?.time;
    const minor = (p) => p.kind === "candlestick" || /bounce|rejection/i.test(p.name);
    for (const p of data.patterns) {
      if (p.date < firstTime) continue;
      const up = p.direction > 0;
      markers.push({
        time: p.date, position: up ? "belowBar" : "aboveBar", color: up ? t.bull : t.bear,
        shape: up ? "arrowUp" : "arrowDown", text: p.kind === "chart" && !minor(p) ? shortName(p.name) : "",
        size: minor(p) ? 0.6 : 1,
      });
    }
    markers.sort((a, b) => (a.time < b.time ? -1 : a.time > b.time ? 1 : 0));
    candles.setMarkers(markers);
  }
  main.timeScale().setVisibleLogicalRange({ from: Math.max(0, c.candles.length - 180), to: c.candles.length + 3 });

  // RSI pane, padded with whitespace so its bar indices line up with the price pane.
  const rsi = LW.createChart(rsiEl, baseOptions(t));
  const rsiLine = rsi.addLineSeries({ color: t.sma200, lineWidth: 2, priceLineVisible: false, lastValueVisible: true });
  const rsiMap = new Map(c.rsi.map((p) => [p.time, p.value]));
  rsiLine.setData(c.candles.map((b) => (rsiMap.has(b.time) ? { time: b.time, value: rsiMap.get(b.time) } : { time: b.time })));
  for (const [lvl, title] of [[70, "70"], [30, "30"]]) {
    rsiLine.createPriceLine({ price: lvl, color: t.axis, lineWidth: 1, lineStyle: LW.LineStyle.Solid, axisLabelVisible: false, title });
  }
  rsi.priceScale("right").applyOptions({ scaleMargins: { top: 0.1, bottom: 0.1 } });

  let syncing = false;
  const sync = (from, to) => (range) => {
    if (syncing || !range) return;
    syncing = true;
    to.timeScale().setVisibleLogicalRange(range);
    syncing = false;
  };
  main.timeScale().subscribeVisibleLogicalRangeChange(sync(main, rsi));
  rsi.timeScale().subscribeVisibleLogicalRangeChange(sync(rsi, main));
  rsi.timeScale().setVisibleLogicalRange(main.timeScale().getVisibleLogicalRange());

  // Hover legend (crosshair) for both panes.
  const candleByTime = new Map(c.candles.map((b) => [b.time, b]));
  const maByTime = Object.fromEntries(maDefs.map(([k]) => [k, new Map(c[k].map((p) => [p.time, p.value]))]));
  const lastTime = c.candles[c.candles.length - 1].time;

  function showLegend(time) {
    const b = candleByTime.get(time);
    if (!b) return;
    const parts = [
      `<span>${esc(time)}</span>`,
      `<span>O <b>${num(b.open)}</b> H <b>${num(b.high)}</b> L <b>${num(b.low)}</b> C <b>${num(b.close)}</b></span>`,
      `<span>Vol <b>${compact(b.volume)}</b></span>`,
    ];
    if (opts.ma) {
      for (const [k, label, color] of maDefs) {
        const v = maByTime[k].get(time);
        if (v !== undefined) parts.push(`<span><i class="sw" style="background:${color}"></i>${label} <b>${num(v)}</b></span>`);
      }
    }
    const pats = byDate.get(time);
    if (pats) parts.push(`<span class="pat">${pats.map((p) => `${p.direction > 0 ? "▲" : "▼"} ${esc(p.name)}`).join(" · ")}</span>`);
    legend.innerHTML = parts.join("");
    const r = rsiMap.get(time);
    rsiLegend.innerHTML = `<span>RSI 14 <b>${r !== undefined ? num(r, 1) : "–"}</b></span><span>70 overbought · 30 oversold</span>`;
  }
  showLegend(lastTime);

  const onMove = (source, other, otherSeries, getVal) => (param) => {
    if (!param.time) { showLegend(lastTime); other.clearCrosshairPosition(); return; }
    showLegend(param.time);
    const v = getVal(param.time);
    if (v !== undefined) other.setCrosshairPosition(v, param.time, otherSeries);
  };
  main.subscribeCrosshairMove(onMove(main, rsi, rsiLine, (tm) => rsiMap.get(tm)));
  rsi.subscribeCrosshairMove(onMove(rsi, main, candles, (tm) => candleByTime.get(tm)?.close));

  price_ = { main, rsi };
}

function shortName(name) {
  return name.replace(" breakout", "").replace(" breakdown", "").replace("Head & shoulders", "H&S")
    .replace("Inverse head & shoulders", "Inv H&S").replace("Support bounce", "Bounce")
    .replace("Resistance rejection", "Reject").replace(" RSI divergence", " div").replace("Bullish", "Bull").replace("Bearish", "Bear")
    .replace(" triangle", " tri");
}

let equity_ = null;

export function renderEquityChart(el, legendEl, curve) {
  if (equity_) { equity_.remove(); equity_ = null; }
  if (!curve || !curve.length) return;
  const t = theme();
  const ch = LW.createChart(el, {
    ...baseOptions(t),
    localization: { priceFormatter: (v) => `${v.toFixed(0)}%` },
    handleScroll: false, handleScale: false,
  });
  const strat = ch.addLineSeries({ color: t.bull, lineWidth: 2, priceLineVisible: false, lastValueVisible: true, title: "" });
  const bh = ch.addLineSeries({ color: t.alt, lineWidth: 2, priceLineVisible: false, lastValueVisible: true, title: "" });
  strat.setData(curve.map((p) => ({ time: p.time, value: p.strategy })));
  bh.setData(curve.map((p) => ({ time: p.time, value: p.buy_hold })));
  strat.createPriceLine({ price: 0, color: t.axis, lineWidth: 1, lineStyle: LW.LineStyle.Solid, axisLabelVisible: false });
  ch.timeScale().fitContent();
  const byTime = new Map(curve.map((p) => [p.time, p]));
  const last = curve[curve.length - 1];
  const show = (p) => {
    legendEl.innerHTML = `<span>${esc(p.time)}</span>`
      + `<span><i class="sw" style="background:${t.bull}"></i>Following verdicts <b>${p.strategy.toFixed(1)}%</b></span>`
      + `<span><i class="sw" style="background:${t.alt}"></i>Buy &amp; hold <b>${p.buy_hold.toFixed(1)}%</b></span>`;
  };
  show(last);
  ch.subscribeCrosshairMove((param) => show((param.time && byTime.get(param.time)) || last));
  equity_ = ch;
}

// Two lines on one percent axis (e.g. a strategy vs its benchmark). Several can be on a page;
// each element keeps its own chart. curve: [{time, a, b}] in percent; names: [labelA, labelB].
const compare_ = new Map();
export function renderCompareChart(el, legendEl, curve, names) {
  if (compare_.has(el)) { compare_.get(el).remove(); compare_.delete(el); }
  if (!curve || !curve.length) return;
  const t = theme();
  const ch = LW.createChart(el, {
    ...baseOptions(t),
    localization: { priceFormatter: (v) => `${v.toFixed(0)}%` },
    handleScroll: false, handleScale: false,
  });
  const sa = ch.addLineSeries({ color: t.bull, lineWidth: 2, priceLineVisible: false, lastValueVisible: true, title: "" });
  const sb = ch.addLineSeries({ color: t.alt, lineWidth: 2, priceLineVisible: false, lastValueVisible: true, title: "" });
  sa.setData(curve.map((p) => ({ time: p.time, value: p.a })));
  sb.setData(curve.filter((p) => p.b != null).map((p) => ({ time: p.time, value: p.b })));
  sa.createPriceLine({ price: 0, color: t.axis, lineWidth: 1, lineStyle: LW.LineStyle.Solid, axisLabelVisible: false });
  ch.timeScale().fitContent();
  const byTime = new Map(curve.map((p) => [p.time, p]));
  const last = curve[curve.length - 1];
  const show = (p) => {
    legendEl.innerHTML = `<span>${esc(p.time)}</span>`
      + `<span><i class="sw" style="background:${t.bull}"></i>${esc(names[0])} <b>${p.a.toFixed(1)}%</b></span>`
      + (p.b != null ? `<span><i class="sw" style="background:${t.alt}"></i>${esc(names[1])} <b>${p.b.toFixed(1)}%</b></span>` : "");
  };
  show(last);
  ch.subscribeCrosshairMove((param) => show((param.time && byTime.get(param.time)) || last));
  compare_.set(el, ch);
}

export { price };
