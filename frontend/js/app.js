import * as F from "./format.js";
import { renderEquityChart, renderPriceChart } from "./charts.js";
import { openStopDialog, renderAlerts, renderJournal, renderPaper, renderPortfolio, renderRank, renderScan, stopPolling } from "./views.js";

const $ = (s) => document.querySelector(s);
const state = {
  horizon: "position",
  orders: { enabled: false },
  data: null,
  planSide: "long",
  toggles: { ma: true, levels: true, plan: true, markers: true },
  sigFilter: "active",
  sigCategory: "all",
  busy: false,
  signalCount: 40,
};
fetch("/api/config").then((r) => r.json()).then((c) => {
  if (c.signals) { state.signalCount = c.signals; $("#sig-count").textContent = c.signals; }
  if (c.orders) state.orders = c.orders;
  if (c.default_horizon && !state.data && !/[#&]h=/.test(location.hash)) setHorizon(c.default_horizon);
}).catch(() => {});

// Basket description from the calibration metadata, e.g. "250 stocks (Nifty 200 + 50 US large caps)".
function basketText(d) {
  const t = (d.validation.weights && d.validation.weights.tickers) || {};
  const india = (t.india || []).length;
  const us = (t.us || []).length;
  if (!india && !us) return "the calibration basket";
  return `${india + us} stocks (${[india ? `${india} NSE` : "", us ? `${us} US` : ""].filter(Boolean).join(" + ")})`;
}
const EXAMPLES = ["Reliance Industries", "TCS", "HDFC Bank", "Infosys", "Tata Steel", "Apple", "NVIDIA", "Microsoft"];

// ---------------------------------------------------------------- theme
function effectiveDark() {
  const t = document.documentElement.dataset.theme;
  if (t) return t === "dark";
  return window.matchMedia("(prefers-color-scheme: dark)").matches;
}
function setTheme(t) {
  document.documentElement.dataset.theme = t;
  localStorage.setItem("theme", t);
  if (state.data) renderCharts();
}
const savedTheme = localStorage.getItem("theme");
if (savedTheme) document.documentElement.dataset.theme = savedTheme;
$("#theme").addEventListener("click", () => setTheme(effectiveDark() ? "light" : "dark"));
window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
  if (!document.documentElement.dataset.theme && state.data) renderCharts();
});

// ---------------------------------------------------------------- horizon
const segButtons = [...document.querySelectorAll(".seg button")];
function setHorizon(h) {
  state.horizon = h;
  segButtons.forEach((b) => b.setAttribute("aria-checked", String(b.dataset.h === h)));
}
segButtons.forEach((b) => b.addEventListener("click", () => {
  setHorizon(b.dataset.h);
  if (state.data) analyze(state.data.symbol);
}));

// ---------------------------------------------------------------- search + autocomplete
const input = $("#q");
const list = $("#suggest");
let suggestTimer = null;
let suggestItems = [];
let activeIdx = -1;
let suggestSeq = 0;

function closeSuggest() {
  list.hidden = true;
  input.setAttribute("aria-expanded", "false");
  activeIdx = -1;
}
function paintSuggest() {
  list.innerHTML = suggestItems.map((r, i) => `
    <li role="option" id="opt-${i}" aria-selected="${i === activeIdx}" data-i="${i}">
      <span class="sym">${F.esc(r.symbol)}</span><span>${F.esc(r.name)}</span>
      <span class="ex">${F.esc(r.exchange)}${r.type && r.type !== "EQUITY" ? " · " + F.esc(r.type) : ""}</span>
    </li>`).join("");
  list.hidden = suggestItems.length === 0;
  input.setAttribute("aria-expanded", String(!list.hidden));
  if (activeIdx >= 0) input.setAttribute("aria-activedescendant", `opt-${activeIdx}`);
  else input.removeAttribute("aria-activedescendant");
}
input.addEventListener("input", () => {
  clearTimeout(suggestTimer);
  const q = input.value.trim();
  if (q.length < 2) { closeSuggest(); return; }
  suggestTimer = setTimeout(async () => {
    const seq = ++suggestSeq;
    try {
      const r = await fetch(`/api/search?q=${encodeURIComponent(q)}`);
      if (!r.ok || seq !== suggestSeq) return;
      suggestItems = (await r.json()).results || [];
      activeIdx = -1;
      paintSuggest();
    } catch { /* suggestions are optional */ }
  }, 220);
});
input.addEventListener("keydown", (e) => {
  if (list.hidden) return;
  if (e.key === "ArrowDown") { activeIdx = Math.min(suggestItems.length - 1, activeIdx + 1); paintSuggest(); e.preventDefault(); }
  else if (e.key === "ArrowUp") { activeIdx = Math.max(-1, activeIdx - 1); paintSuggest(); e.preventDefault(); }
  else if (e.key === "Escape") closeSuggest();
  else if (e.key === "Enter" && activeIdx >= 0) { e.preventDefault(); pick(suggestItems[activeIdx]); }
});
list.addEventListener("mousedown", (e) => {
  const li = e.target.closest("li");
  if (li) { e.preventDefault(); pick(suggestItems[+li.dataset.i]); }
});
input.addEventListener("blur", () => setTimeout(closeSuggest, 100));
function pick(item) {
  input.value = item.symbol;
  closeSuggest();
  analyze(item.symbol);
}
$("#search-form").addEventListener("submit", (e) => {
  e.preventDefault();
  closeSuggest();
  const q = input.value.trim();
  if (q) analyze(q);
});
$("#examples").innerHTML = EXAMPLES.map((x) => `<button type="button" class="chip">${F.esc(x)}</button>`).join("");
$("#examples").addEventListener("click", (e) => {
  const b = e.target.closest(".chip");
  if (b) { input.value = b.textContent; analyze(b.textContent); }
});

// ---------------------------------------------------------------- analyze
async function analyze(q) {
  if (state.busy) return;
  if ($("#analyze-view").hidden) showView("analyze");
  state.busy = true;
  $("#go").disabled = true;
  const status = $("#status");
  status.className = "status";
  status.innerHTML = `<span class="spinner"></span>Analyzing ${F.esc(q)}: downloading price history, scanning ${state.signalCount} signals and patterns, replaying past verdicts…`;
  $("#result").classList.toggle("stale", !!state.data);
  try {
    const r = await fetch(`/api/analyze?q=${encodeURIComponent(q)}&horizon=${state.horizon}`);
    const body = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(body.detail || `Request failed (${r.status})`);
    state.data = body;
    state.planSide = body.plan.bias === "short" ? "short" : "long";
    state.hash = `#q=${encodeURIComponent(body.symbol)}&h=${state.horizon}`;
    history.replaceState(null, "", state.hash);
    document.title = `${body.symbol}: ${body.verdict.action} · Signal Desk`;
    status.innerHTML = "";
    $("#empty").hidden = true;
    $("#result").hidden = false;
    render();
  } catch (err) {
    status.className = "status error";
    status.textContent = err.message || String(err);
  } finally {
    $("#result").classList.remove("stale");
    state.busy = false;
    $("#go").disabled = false;
  }
}

// ---------------------------------------------------------------- render
function render() {
  const d = state.data;
  F.setCurrency(d.currency);
  renderVerdict(d);
  renderPlan(d);
  renderBreakdown(d);
  renderPatterns(d);
  renderSignals(d);
  renderValidation(d);
  renderNews(d);
  renderCharts();
  $("#disclaimer").textContent = d.disclaimer;
}

function renderCharts() {
  const d = state.data;
  if (!d) return;
  renderPriceChart(d, { ...state.toggles, planSide: state.planSide });
  const curve = d.validation.stock && d.validation.stock.curve;
  const eq = $("#equity-chart");
  if (eq) renderEquityChart(eq, $("#equity-legend"), curve);
  if (!$("#price-table").hidden) renderPriceTable(d);
}

function badgeClass(action) {
  return action.includes("BUY") ? "bull" : action.includes("SELL") ? "bear" : "hold";
}

function renderVerdict(d) {
  const v = d.verdict;
  const p = d.price;
  const up = p.change >= 0;
  const pos = (s) => `${((Math.max(-100, Math.min(100, s)) + 100) / 2).toFixed(2)}%`;
  const thr = d.thresholds;
  const tr = v.track_record;
  const trackLine = tr ? (
    `<p class="small muted">Track record of <b>${F.esc(tr.action)}</b> readings, ${F.esc(tr.period[0])} to ${F.esc(tr.period[1])}
     (${tr.symbols} ${tr.market === "india" ? "NSE" : tr.market === "us" ? "US" : ""} stocks, data the model never trained on):
     ${tr.measures} after ${d.horizon.days} trading days <b>${F.pct(tr.hit_rate)}</b> of the time vs a base rate of
     ${F.pct(tr.base_rate)} (${tr.n.toLocaleString()} readings).</p>`) : "";
  const isBear = v.score < 0;
  const ds = d.data_source || {};
  const cc = ds.cross_check;
  const applied = (ds.splits || []).filter((s) => s.applied);
  const sourceBits = [
    `Prices: <b>${F.esc(ds.label || "Yahoo Finance")}</b>`,
    ds.adjusted ? `adjusted for ${F.esc(ds.adjusted)}` : "",
    applied.length ? `${applied.length} split/bonus ${applied.length > 1 ? "events" : "event"} applied (latest ${F.esc(applied[applied.length - 1].date)})` : "",
    cc ? `close on ${F.esc(F.dateLabel(cc.date))} ${cc.ok ? "matches" : "<b>differs from</b>"} Yahoo (${F.pct(cc.diff_pct, 2, true)})` : "",
  ].filter(Boolean);
  const rg = d.regime;
  const ev = d.events;
  const dl = d.delivery;
  const held = d.position;
  const ctxBits = [
    rg ? `Market: <b>${F.esc(rg.label)}</b> (${F.esc(d.benchmark.name)} ${F.pct(rg.index_vs_200d, 1, true)} vs its 200-day average, ${rg.days} days)${rg.scoring === "regime" ? " · signals weighted for this regime" : ""}` : "",
    ev ? `Results: <b class="${ev.within_horizon ? "down-text" : ""}">${F.esc(F.dateLabel(ev.results_date))}</b> (${ev.business_days} trading days${ev.within_horizon ? ", inside this horizon" : ""})` : "",
    dl ? `Delivery ${F.num(dl.last_pct, 0)}% on ${F.esc(F.dateLabel(dl.last_date))} (20-day avg ${F.num(dl.avg20, 0)}%)` : "",
    held ? `You hold <b>${F.num(held.qty, 0)}</b> @ ${F.price(held.avg_price)} (${F.pct(p.last / held.avg_price - 1, 1, true)})` : "",
    d.fundamentals ? `Fundamentals: <b class="${d.fundamentals.quality === "weak" ? "down-text" : d.fundamentals.quality === "strong" ? "up-text" : ""}">${F.esc(d.fundamentals.quality)}</b>` : "",
    d.insider && d.insider.label !== "none" ? `Insiders (${d.insider.days} days): <b class="${d.insider.label === "buying" ? "up-text" : d.insider.label === "selling" ? "down-text" : ""}">${F.esc(d.insider.label)}</b>` : "",
  ].filter(Boolean);
  $("#verdict").innerHTML = `
    <div class="stock-head">
      <div>
        <div class="stock-name">${F.esc(d.name)}</div>
        <div class="stock-meta">${F.esc(d.symbol)} · ${F.esc(d.exchange)} · data as of ${F.esc(F.dateLabel(d.as_of))} · ${F.esc(d.horizon.label)}</div>
        <div class="stock-meta source-line">${sourceBits.join(" · ")}</div>
        ${ctxBits.length ? `<div class="stock-meta source-line">${ctxBits.join(" · ")}</div>` : ""}
      </div>
      <div>
        <button type="button" class="watch-btn" id="watch-btn" aria-pressed="${!!d.in_watchlist}">${d.in_watchlist ? "★ Watching" : "☆ Watch"}</button>
        <div class="price-big">${F.price(p.last)}</div>
        <div class="delta ${up ? "up-text" : "down-text"}">${up ? "▲" : "▼"} ${F.num(Math.abs(p.change))} (${F.pct(p.change_pct, 2, true)})</div>
      </div>
    </div>
    <div class="verdict-row">
      <span class="badge ${badgeClass(v.action)}">${v.action.includes("BUY") ? "▲" : v.action.includes("SELL") ? "▼" : "■"} ${F.esc(v.action)}</span>
      <div class="verdict-stats">
        <div class="stat"><div class="k">Score</div><div class="v">${F.signed(v.score)}</div></div>
        <div class="stat"><div class="k">Confidence</div><div class="v">${F.esc(v.confidence_label)} <span class="small muted">${Math.round(v.confidence)}/100</span></div></div>
        <div class="stat"><div class="k">RSI 14</div><div class="v">${F.num(p.rsi, 0)}</div></div>
        <div class="stat"><div class="k">52-week range</div><div class="v small">${F.price(p.low52)} – ${F.price(p.high52)}</div></div>
      </div>
    </div>
    <div class="gauge" role="img" aria-label="Score ${Math.round(v.score)} on a scale from -100 strong sell to +100 strong buy">
      <div class="gauge-track">
        <div class="gauge-zone" style="left:0;width:${pos(-thr.strong)};background:color-mix(in srgb, var(--bear) 45%, transparent);border-radius:5px 0 0 5px"></div>
        <div class="gauge-zone" style="left:${pos(-thr.strong)};width:calc(${pos(-thr.buy)} - ${pos(-thr.strong)});background:color-mix(in srgb, var(--bear) 20%, transparent)"></div>
        <div class="gauge-zone neutral" style="left:${pos(-thr.buy)};width:calc(${pos(thr.buy)} - ${pos(-thr.buy)})"></div>
        <div class="gauge-zone" style="left:${pos(thr.buy)};width:calc(${pos(thr.strong)} - ${pos(thr.buy)});background:color-mix(in srgb, var(--bull) 20%, transparent)"></div>
        <div class="gauge-zone" style="left:${pos(thr.strong)};right:0;background:color-mix(in srgb, var(--bull) 45%, transparent);border-radius:0 5px 5px 0"></div>
        <div class="gauge-marker" style="left:${pos(v.score)}"></div>
      </div>
      <div class="gauge-scale"><span>Strong sell</span><span>Sell</span><span>Hold</span><span>Buy</span><span>Strong buy</span></div>
    </div>
    <p>${F.esc(v.summary)}</p>
    ${trackLine}
    ${v.warnings.map((w) => `<div class="callout">⚠ ${F.esc(w)}</div>`).join("")}
    ${companyHtml(d)}
    <div class="reasons ${isBear ? "bearish" : ""}">
      <div class="for"><h3>${isBear ? "Why bearish" : "Why bullish"}</h3>
        <ul>${v.reasons_for.map((r) => `<li>${F.esc(r.text)} <span class="muted small">(${F.signed(r.contribution, 1)})</span></li>`).join("") || "<li class='muted'>No strong signals</li>"}</ul></div>
      <div class="against"><h3>What argues against</h3>
        <ul>${v.reasons_against.map((r) => `<li>${F.esc(r.text)} <span class="muted small">(${F.signed(r.contribution, 1)})</span></li>`).join("") || "<li class='muted'>Nothing significant</li>"}</ul></div>
    </div>
    ${d.pending_patterns.length ? `<div class="pending"><b>Patterns forming:</b> ${d.pending_patterns.map((p) =>
      `${p.direction > 0 ? "▲" : p.direction < 0 ? "▼" : "◆"} ${F.esc(p.name)}. ${F.esc(p.detail)}`).join("<br>")}</div>` : ""}
  `;
  $("#watch-btn").addEventListener("click", async (e) => {
    const on = !d.in_watchlist;
    e.target.disabled = true;
    try {
      const r = await fetch(on ? "/api/watchlist" : `/api/watchlist/${encodeURIComponent(d.symbol)}`, {
        method: on ? "POST" : "DELETE", headers: { "Content-Type": "application/json" },
        body: on ? JSON.stringify({ symbol: d.symbol, name: d.name }) : undefined,
      });
      if (r.ok) d.in_watchlist = on;
    } finally {
      e.target.disabled = false;
      e.target.setAttribute("aria-pressed", String(!!d.in_watchlist));
      e.target.textContent = d.in_watchlist ? "★ Watching" : "☆ Watch";
    }
  });
}

// Fundamentals flags and insider trades: context, not part of the backtested score.
function companyHtml(d) {
  const f = d.fundamentals;
  const ins = d.insider;
  if (!f && !ins) return "";
  const lvl = { red: "bear", amber: "neutral", green: "bull" };
  const fx = f ? `<div><h3>Fundamentals <span class="small muted">(Yahoo Finance, not backtested)</span></h3>
      <div class="flag-row">${(f.flags || []).map((x) => `<span class="tag ${lvl[x.level]}">${F.esc(x.text)}</span>`).join(" ") || "<span class='small muted'>No red flags.</span>"}</div>
      <p class="small muted" style="margin:6px 0 0">${[
        f.pe != null ? `P/E ${F.num(f.pe, 1)}` : "", f.roe != null ? `ROE ${F.pct(f.roe, 0)}` : "",
        f.profit_margin != null ? `margin ${F.pct(f.profit_margin, 0)}` : "", f.revenue_growth != null ? `sales ${F.pct(f.revenue_growth, 0, true)} y/y` : "",
        f.earnings_growth != null ? `profit ${F.pct(f.earnings_growth, 0, true)} y/y` : "",
        f.debt_to_equity != null ? `debt/equity ${F.num(f.debt_to_equity / 100, 2)}` : "", f.sector ? F.esc(f.sector) : ""].filter(Boolean).join(" · ")}</p></div>` : "";
  const crore = (v) => (v ? `₹${F.num(v / 1e7, 2)} cr` : "₹0");
  const ix = ins ? `<div><h3>Insider trades <span class="small muted">(NSE filings, last ${ins.days} days)</span></h3>
      <p class="small" style="margin:0">Promoters, directors and KMP bought <b>${crore(ins.insider_buy_value)}</b> and sold <b>${crore(ins.insider_sell_value)}</b> on the open market
        (${ins.buyers} buying, ${ins.sellers} selling)${ins.pledge_events ? `; ${ins.pledge_events} pledge event${ins.pledge_events > 1 ? "s" : ""}` : ""}.</p>
      <ul class="small plain">${(ins.recent || []).slice(0, 4).map((r) => `<li><span class="senti ${r.score > 0 ? "bullish" : r.score < 0 ? "bearish" : "neutral"}">${r.score > 0 ? "+" : r.score < 0 ? "−" : "·"}</span>
        ${F.esc(F.dateLabel(r.date))} ${F.esc(r.who)} ${F.esc(r.person || "")}: ${F.esc(r.txn || "")} ${F.num(r.qty || 0, 0)} via ${F.esc(r.mode || "?")}${r.value ? ` (${crore(r.value)})` : ""}</li>`).join("")}</ul></div>` : "";
  return `<div class="company-box ${fx && ix ? "" : "single"}">${fx}${ix}</div>`;
}

function renderPlan(d) {
  const plan = d.plan;
  const side = state.planSide;
  const p = plan[side];
  const long = side === "long";
  const biasText = {
    long: "The verdict favours buying. The long plan below is the active one.",
    short: "The verdict favours selling. If you own it, use the stop and triggers to plan your exit; most cash accounts cannot short.",
    wait: "No clear edge right now: wait for a trigger below. Both plans are ready if one fires.",
  }[plan.bias];
  const targets = p.targets.map((t, i) => `
      <div><span class="dot" style="background:var(${long ? "--bull" : "--bear"})"></span><b>T${i + 1} ${F.price(t.price)}</b>
      <span class="sub"> · ${t.rr ? t.rr.toFixed(1) + "R" : ""} · ${F.esc(t.basis)} · ${F.pct((t.price - p.entry) / p.entry, 1, true)}</span></div>`).join("");
  const trig = plan.triggers;
  const sizer = JSON.parse(localStorage.getItem("sizer") || '{"account":100000,"risk":1}');
  $("#plan").innerHTML = `
    <div class="card-head">
      <h2>Trade plan</h2>
      <div class="tabs" role="tablist" aria-label="Plan side">
        <button role="tab" data-side="long" aria-selected="${long}">Buy (long)</button>
        <button role="tab" data-side="short" aria-selected="${!long}">Sell / short</button>
      </div>
    </div>
    <p class="small muted">${F.esc(biasText)}</p>
    <table class="plan-table">
      <tr><th>Entry zone</th><td><div class="main">${F.price(p.entry_zone[0])} – ${F.price(p.entry_zone[1])}</div>
        <div class="sub">Reference entry ${F.price(p.entry)}</div></td></tr>
      <tr><th>Stop-loss</th><td><div class="main ${long ? "down-text" : "up-text"}">${F.price(p.stop_loss)}</div>
        <div class="sub">${F.esc(p.stop_basis)}. Risk ${F.price(p.risk_per_share)} per share (${F.pct(p.risk_pct)}).</div></td></tr>
      <tr><th>Targets</th><td>${targets}</td></tr>
      <tr><th>Trailing stop</th><td><div>${F.price(plan.trailing_stop[side])}</div>
        <div class="sub">${long ? "Highest high of 22 days minus 3 ATR" : "Lowest low of 22 days plus 3 ATR"}; ATR is ${F.price(plan.atr)} (${F.pct(plan.atr_pct)} a day).
        ${(long ? plan.trailing_stop.long >= plan.price : plan.trailing_stop.short <= plan.price)
          ? " Not active yet: it is on the wrong side of the current price, so use the stop-loss until price moves past it." : ""}</div></td></tr>
    </table>
    ${p.notes.length ? `<ul class="notes">${p.notes.map((n) => `<li>${F.esc(n)}</li>`).join("")}</ul>` : ""}
    <div class="section"><h3>When to act</h3>
      <div class="trigger"><span class="tag bull">BUY</span><span>${F.esc(trig.buy.text)}</span></div>
      <div class="trigger"><span class="tag bear">SELL</span><span>${F.esc(trig.sell.text)}</span></div>
      ${(trig.patterns || []).map((t) => `<div class="trigger"><span class="tag ${t.side === "buy" ? "bull" : "bear"}">${t.side.toUpperCase()}</span><span>${F.esc(t.name)}: ${F.esc(t.text)}</span></div>`).join("")}
    </div>
    <div class="section"><h3>If you already hold it</h3><p class="small" style="margin:0">${F.esc(plan.holding_advice)}</p>
      ${state.orders.enabled && d.position && (d.position.sources || []).includes("Angel One")
        ? `<button type="button" class="btn" id="set-stop" style="margin-top:6px">Set stop-loss on Angel One…</button>` : ""}</div>
    ${planRulesHtml(d)}
    <div class="section"><h3>Position size</h3>
      <div class="sizer">
        <label>Account size<input id="acct" type="number" min="0" step="1000" value="${sizer.account}"></label>
        <label>Risk per trade (%)<input id="riskp" type="number" min="0.1" max="10" step="0.1" value="${sizer.risk}"></label>
        <div class="sizer-out" id="sizer-out" aria-live="polite"></div>
      </div>
    </div>`;
  const ss = $("#set-stop");
  if (ss) {
    const trail = plan.trailing_stop.long;
    const suggested = trail && trail < plan.price ? trail : plan.long.stop_loss;
    ss.addEventListener("click", () => openStopDialog(d.symbol, suggested, d.position.qty));
  }
  $("#plan").querySelectorAll("[data-side]").forEach((b) => b.addEventListener("click", () => {
    state.planSide = b.dataset.side;
    renderPlan(state.data);
    renderCharts();
  }));
  const upd = () => {
    const acct = +$("#acct").value || 0;
    const risk = +$("#riskp").value || 0;
    localStorage.setItem("sizer", JSON.stringify({ account: acct, risk }));
    const qty = p.risk_per_share > 0 ? Math.floor((acct * risk / 100) / p.risk_per_share) : 0;
    const capital = qty * p.entry;
    const t1 = p.targets[0];
    $("#sizer-out").innerHTML = qty > 0
      ? `<b>${qty.toLocaleString()} shares</b> · capital ${F.price(capital)}${capital > acct ? " <span class='down-text'>(more than the account; reduce size)</span>" : ""}
         <br>Loss if stopped: ${F.price(qty * p.risk_per_share)} · gain at T1: ${F.price(qty * Math.abs(t1.price - p.entry))}`
      : "Enter an account size and risk to size the position.";
  };
  $("#acct").addEventListener("input", upd);
  $("#riskp").addEventListener("input", upd);
  upd();
}

function planRulesHtml(d) {
  const ru = d.plan.rules;
  if (!ru) return "";
  const rec = d.plan.record;
  const w = d.validation.weights || {};
  const line = (s) => (s && s.trades ? `${s.trades.toLocaleString()} trades · win ${F.pct(s.win_rate, 0)} · ${F.signed(s.avg_r, 2)} R/trade · ${F.signed(s.r_per_year, 1)} R/stock-year` : "no trades");
  const sel = rec && rec.selection;
  const cand = sel && sel.candidate;
  const candText = cand ? `${F.num(cand.stop_mult, 1)} ATR stop, ${cand.target_r ? F.num(cand.target_r, 1) + "R target" : "no fixed target"}` : "";
  const how = sel ? (sel.adopted
    ? `Chosen from 20 stop/target pairs on ${sel.fit[0].slice(0, 4)}–${sel.fit[1].slice(0, 4)} and confirmed on ${sel.validate[0].slice(0, 4)}–${sel.validate[1].slice(0, 4)}, where it beat the default rules.`
    : cand
      ? `The best of 20 stop/target pairs on ${sel.fit[0].slice(0, 4)}–${sel.fit[1].slice(0, 4)} (${candText}) did not beat the default rules on ${sel.validate[0].slice(0, 4)}–${sel.validate[1].slice(0, 4)}, so the defaults are kept.`
      : `None of 20 stop/target pairs made money on ${sel.fit[0].slice(0, 4)}–${sel.fit[1].slice(0, 4)} at this horizon, so the defaults are kept.`) : "";
  const same = rec && rec.default_params && rec.default_params.stop_mult === ru.stop_mult && rec.default_params.target_r === ru.target_r;
  return `<div class="section"><h3>Tested exit rules</h3>
    <p class="small" style="margin:0">${F.esc(ru.text)}.${ru.calibrated ? "" : " <span class='muted'>(defaults: run calibration to test and tune them)</span>"}</p>
    ${how ? `<p class="small muted" style="margin:4px 0 0">${F.esc(how)}</p>` : ""}
    ${rec && rec.oos ? `<table class="data compact" style="margin-top:6px"><tbody>
      <tr><td>These rules, ${F.esc(w.eval_start || "")} to ${F.esc(w.eval_end || "")} (unseen)</td><td class="r">${line(rec.oos)}</td></tr>
      ${same ? "" : `<tr><td class="muted">Default rules (${F.num(rec.default_params.stop_mult, 1)} ATR, ${F.num(rec.default_params.target_r, 1)}R), same period</td><td class="r muted">${line(rec.default_oos)}</td></tr>`}
    </tbody></table>
    <p class="small muted">Long trades on every BUY reading across the basket: entry next open, ATR stop, trailing stop, 0.1% cost a side.
      R = the amount risked; at 1% risk per trade, ${F.signed(rec.oos.avg_r, 3)} R/trade is ${F.signed(rec.oos.avg_r, 3)}% of the account per trade, before slippage.</p>` : ""}</div>`;
}

function renderBreakdown(d) {
  const comps = d.components;
  const compBox = (key, label) => {
    const c = comps.find((x) => x.key === key);
    if (key === "ml") {
      const ml = d.validation.ml;
      if (!ml) return `<div class="comp"><div class="k">${label}</div><div class="v muted">–</div><div class="w">Not enough history</div></div>`;
      if (!c || c.weight === 0) return `<div class="comp"><div class="k">${label}</div><div class="v muted">Excluded</div>
        <div class="w">No proven edge on this stock (AUC ${F.num(ml.auc, 2)})</div></div>`;
    }
    if (key === "news" && !c) return `<div class="comp"><div class="k">${label}</div><div class="v muted">–</div><div class="w">${d.news ? "No usable news" : "Off"}</div></div>`;
    return `<div class="comp"><div class="k">${label}</div><div class="v">${F.signed(c.score)}</div><div class="w">${F.pct(c.share, 0)} of verdict</div></div>`;
  };
  const cats = d.categories.slice();
  const rows = cats.map((c) => ({ label: c.label, score: c.score, sub: `${c.bullish} ▲ · ${c.bearish} ▼ · ${c.neutral} neutral` }));
  const maxAbs = Math.max(5, ...rows.map((r) => Math.abs(r.score)));
  const offsetNote = Math.abs(d.baseline_offset) >= 1
    ? `<p class="small muted">The categories add up to ${F.signed(rows.reduce((a, r) => a + r.score, 0), 1)}. The score
       adds ${F.signed(d.baseline_offset, 1)} to that because 0 is set at the median historical reading, not at "no signals".</p>` : "";
  $("#breakdown").innerHTML = `
    <div class="card-head"><h2>What drives the score</h2></div>
    <div class="components">${compBox("technical", "Technical patterns")}${compBox("ml", "ML model")}${compBox("news", "News sentiment")}</div>
    <h3>Technical score by category (points)</h3>
    <div class="bars" style="margin-top:10px">
      ${rows.map((r) => {
        const w = (Math.abs(r.score) / maxAbs) * 50;
        return `<div class="bar-label">${F.esc(r.label)}<span class="sub">${F.esc(r.sub)}</span></div>
          <div class="bar-track" title="${F.esc(r.label)}: ${F.signed(r.score, 1)} points">
            <div class="bar ${r.score >= 0 ? "pos" : "neg"}" style="width:${w.toFixed(2)}%"></div></div>
          <div class="bar-val">${F.signed(r.score, 1)}</div>`;
      }).join("")}
    </div>
    <div class="axis-note"><span>◀ bearish</span><span>bullish ▶</span></div>
    ${offsetNote}
    <p class="small muted">Each signal counts with its measured edge: how much more often than usual price moved its way over
      ${d.horizon.days} days, pooled over ${basketText(d)} from ${F.esc(d.validation.weights.prior_start || "")} to
      ${F.esc(d.validation.weights.prior_end || "")}. Signals that historically worked backwards count as contrarian.
      ${d.regime && d.regime.scoring === "regime" ? `Edges are measured separately for bull, mixed and bear markets; today uses the <b>${F.esc(d.regime.label.toLowerCase())}</b> set.` : ""}</p>`;
}

function renderSignals(d) {
  const cats = [...new Set(d.signals.map((s) => s.category))];
  const labels = Object.fromEntries(d.categories.map((c) => [c.key, c.label]));
  const f = state.sigFilter;
  let rows = d.signals.filter((s) => (f === "all" ? true : f === "contrarian" ? s.active && s.contrarian : s.active));
  if (state.sigCategory !== "all") rows = rows.filter((s) => s.category === state.sigCategory);
  const sideStats = (s) => {
    const side = s.textbook > 0 ? "bull" : s.textbook < 0 ? "bear" : null;
    if (!side) return { pooled: "–", own: "–" };
    const r = s.reliability[side];
    const pooled = r.prior_edge !== null && r.prior_edge !== undefined
      ? `${F.pp(r.prior_edge)}<span class="muted small"> · n ${(r.prior_n || 0).toLocaleString()}</span>` : "–";
    const own = r.n ? `${F.pct(r.hit_rate, 0)} <span class="muted small">of ${r.n} · ${F.pp(r.edge)}</span>` : "<span class='muted'>never fired</span>";
    return { pooled, own };
  };
  $("#signals").innerHTML = `
    <div class="card-head">
      <h2>All signals</h2>
      <div class="filter-row">
        <label class="small muted">Show <select id="sig-filter">
          <option value="active" ${f === "active" ? "selected" : ""}>Active now</option>
          <option value="contrarian" ${f === "contrarian" ? "selected" : ""}>Contrarian only</option>
          <option value="all" ${f === "all" ? "selected" : ""}>All ${d.signals.length}</option></select></label>
        <label class="small muted">Category <select id="sig-cat"><option value="all">All</option>
          ${cats.map((c) => `<option value="${c}" ${state.sigCategory === c ? "selected" : ""}>${F.esc(labels[c] || c)}</option>`).join("")}</select></label>
      </div>
    </div>
    <div class="table-scroll" style="max-height:520px">
    <table class="data">
      <thead><tr><th>Signal</th><th>Reading now</th><th>Textbook</th><th>Counts as</th><th class="r">Points</th>
        <th class="r">Pooled edge</th><th class="r">On this stock</th></tr></thead>
      <tbody>${rows.map((s) => {
        const st = sideStats(s);
        const tb = s.textbook > 0 ? "bullish" : s.textbook < 0 ? "bearish" : "neutral";
        return `<tr class="${s.active ? "" : "inactive"}">
          <td>${F.esc(s.name)}<div class="small muted">${F.esc(labels[s.category] || s.category)} · ${s.kind}</div></td>
          <td>${F.esc(s.detail || (s.active ? "" : "Not active"))}</td>
          <td class="vote ${F.dir(s.textbook)}">${F.arrow(s.textbook)} ${tb}</td>
          <td class="vote ${F.dir(s.vote)}">${F.arrow(s.vote)}${s.contrarian ? ' <span class="small muted">contrarian</span>' : ""}</td>
          <td class="r">${s.active ? F.signed(s.contribution, 1) : "–"}</td>
          <td class="r">${st.pooled}</td>
          <td class="r">${st.own}</td></tr>`;
      }).join("") || `<tr><td colspan="7" class="muted">No signals match.</td></tr>`}</tbody>
    </table></div>
    <p class="small muted">Pooled edge: extra hit rate over the base rate across ${basketText(d)} (this is what the score uses).
      On this stock: how often price moved the textbook way after this signal on ${F.esc(d.symbol)} over the last 5 years. Shown
      for reference; out-of-sample tests found single-stock estimates too noisy to weight by.</p>`;
  $("#sig-filter").addEventListener("change", (e) => { state.sigFilter = e.target.value; renderSignals(d); });
  $("#sig-cat").addEventListener("change", (e) => { state.sigCategory = e.target.value; renderSignals(d); });
}

function renderPatterns(d) {
  const pend = d.pending_patterns.map((p) => `
    <li><span class="when"><span class="senti neutral">forming</span></span><span class="arrow ${F.dir(p.direction)}">${F.arrow(p.direction)}</span>
      <span class="what"><b>${F.esc(p.name)}</b><span class="sub">${F.esc(p.detail)}</span></span></li>`).join("");
  const items = d.patterns.slice(0, 40).map((p) => {
    const rel = p.reliability && p.reliability.prior_edge !== null && p.reliability.prior_edge !== undefined
      ? ` · pooled edge ${F.pp(p.reliability.prior_edge)}` : "";
    return `<li><span class="when">${F.esc(F.dateLabel(p.date))}</span><span class="arrow ${F.dir(p.direction)}">${F.arrow(p.direction)}</span>
      <span class="what"><b>${F.esc(p.name)}</b><span class="sub">${F.esc(p.kind === "chart" ? p.detail : p.detail + rel)}</span></span></li>`;
  }).join("");
  $("#patterns").innerHTML = `
    <div class="card-head"><h2>Detected patterns</h2><span class="small muted">last ${Math.min(400, d.chart.candles.length)} bars; candlesticks: last 120</span></div>
    <div class="scroll-list"><ul class="list">${pend}${items || "<li class='muted'>No patterns detected recently.</li>"}</ul></div>`;
}

function renderValidation(d) {
  const v = d.validation;
  const tr = v.track_record;
  const st = v.stock;
  const ml = v.ml;
  const h = d.horizon.days;
  let html = `<div class="card-head"><h2>How reliable is this?</h2></div>`;
  if (tr) {
    const mk = tr.market === "india" ? "NSE" : tr.market === "us" ? "US" : "NSE + US";
    html += `<h3>Engine track record (${mk}, ${F.esc(v.weights.eval_start)} to ${F.esc(v.weights.eval_end)})</h3>
      <p class="small muted">Every trading day for ${tr.symbols} stocks, scored with weights fixed in ${F.esc(v.weights.prior_end?.slice(0, 4) || "")}
        and checked against what price did over the next ${h} days.</p>
      <table class="data"><thead><tr><th>Verdict</th><th class="r">Readings</th><th class="r">Price higher after ${h}d</th><th class="r">Avg move</th></tr></thead>
      <tbody>${tr.buckets.map((b) => {
        const upRate = b.hit_rate === null ? null : (b.direction >= 0 ? b.hit_rate : 1 - b.hit_rate);
        return `<tr><td>${F.esc(b.action)}</td><td class="r">${b.n.toLocaleString()}</td><td class="r">${F.pct(upRate)}</td><td class="r">${F.pct(b.avg_return, 2, true)}</td></tr>`;
      }).join("")}
      <tr><td class="muted">All days (base rate)</td><td class="r">${tr.samples.toLocaleString()}</td><td class="r">${F.pct(tr.base_up_rate)}</td><td class="r"></td></tr></tbody></table>
      <div class="kpis">
        <div class="kpi"><div class="k">Ranking skill (AUC)</div><div class="v">${F.num(tr.auc, 3)}</div><div class="s">0.5 = coin flip</div></div>
        <div class="kpi"><div class="k">Following verdicts</div><div class="v">${F.pct(tr.strategy.avg_return, 1, true)}</div><div class="s">vs buy &amp; hold ${F.pct(tr.strategy.avg_buy_hold, 1, true)}</div></div>
        <div class="kpi"><div class="k">Worst drawdown (avg)</div><div class="v">${F.pct(tr.strategy.avg_max_drawdown, 0)}</div><div class="s">vs buy &amp; hold ${F.pct(tr.strategy.avg_buy_hold_max_drawdown, 0)}</div></div>
      </div>`;
  } else {
    html += `<div class="callout">Not calibrated yet: run <code>python -m app.calibrate</code> in backend/ to fit pooled weights and measure the track record.</div>`;
  }
  if (st) {
    html += `<div class="section"><h3>On ${F.esc(d.symbol)} since ${F.esc(F.dateLabel(st.test_period[0]))}</h3>
      <div class="kpis">
        <div class="kpi"><div class="k">BUY days → higher</div><div class="v">${F.pct(st.buy_hit_rate, 0)}</div><div class="s">${st.buy_days} days · base ${F.pct(st.base_up_rate, 0)}</div></div>
        <div class="kpi"><div class="k">SELL days → lower</div><div class="v">${F.pct(st.sell_hit_rate, 0)}</div><div class="s">${st.sell_days} days · base ${F.pct(1 - st.base_up_rate, 0)}</div></div>
        <div class="kpi"><div class="k">Following verdicts</div><div class="v">${F.pct(st.strategy_return, 1, true)}</div><div class="s">buy &amp; hold ${F.pct(st.buy_hold_return, 1, true)} · ${st.trades} trades</div></div>
      </div>
      <div class="chart-wrap"><div id="equity-legend" class="legend" style="right:8px"></div><div id="equity-chart" class="equity-chart"></div></div>
      <p class="small muted">Long-only: buy on BUY, sell on SELL, hold through HOLD; 0.1% cost per trade; stops not simulated.
        One stock over this window is a small sample. Read it as a sanity check, not proof.</p></div>`;
  }
  const pr = v.plan;
  if (pr && pr.trades) {
    html += `<div class="section"><h3>Trade plan replayed on ${F.esc(d.symbol)} since ${F.esc(F.dateLabel(pr.period[0]))}</h3>
      <div class="kpis">
        <div class="kpi"><div class="k">Trades</div><div class="v">${pr.trades}</div><div class="s">win rate ${F.pct(pr.win_rate, 0)}</div></div>
        <div class="kpi"><div class="k">Average per trade</div><div class="v">${F.signed(pr.avg_r, 2)} R</div><div class="s">${F.pct(pr.avg_return, 1, true)} per trade</div></div>
        <div class="kpi"><div class="k">Total</div><div class="v">${F.signed(pr.total_r, 1)} R</div><div class="s">avg hold ${F.num(pr.avg_bars, 0)} days</div></div>
      </div>
      <div class="table-scroll" style="max-height:220px"><table class="data"><thead><tr><th>Signal</th><th class="r">Entry</th><th class="r">Exit</th><th>Exit reason</th><th class="r">R</th></tr></thead>
      <tbody>${pr.recent.map((t) => `<tr><td>${F.esc(t.signal)}</td><td class="r">${F.price(t.entry)}</td><td class="r">${F.price(t.exit)} <span class="small muted">${F.esc(t.exit_date)}</span></td>
        <td>${F.esc(t.reason)}</td><td class="r ${t.r >= 0 ? "up-text" : "down-text"}">${F.signed(t.r, 2)}</td></tr>`).join("")}</tbody></table></div>
      <p class="small muted">${F.esc(pr.rules)}. ${pr.out_of_sample ? "Rules and weights were fixed before this period." : "In-sample: no calibration file, so this overlaps the data the weights came from."}</p></div>`;
  }
  if (ml) {
    html += `<div class="section"><h3>Per-stock ML model</h3>
      <p class="small" style="margin:0">Gradient-boosted model trained only on ${F.esc(d.symbol)}, validated walk-forward:
      AUC <b>${F.num(ml.auc, 3)}</b>, accuracy ${F.pct(ml.accuracy)} vs ${F.pct(ml.baseline_accuracy)} for always guessing the usual direction.
      ${ml.skill > 0 ? `Counts for ${F.pct(d.components.find((c) => c.key === "ml")?.share || 0, 0)} of the verdict; model says ${F.pct(ml.probability_up, 0)} chance of a rise.`
        : "No proven edge, so it is excluded from the verdict."}</p></div>`;
  }
  $("#validation").innerHTML = html;
}

function renderNews(d) {
  const n = d.news;
  if (!n) { $("#news").innerHTML = `<div class="card-head"><h2>News</h2></div><p class="muted">News analysis is off.</p>`; return; }
  const chip = (label) => `<span class="senti ${label}">${label}</span>`;
  $("#news").innerHTML = `
    <div class="card-head"><h2>News sentiment</h2>${n.available ? chip(n.label) : ""}</div>
    <p class="small">${F.esc(n.summary)}${n.available ? ` Score ${F.signed(n.score * 100)} · confidence ${F.pct(n.confidence, 0)}.` : ""}</p>
    <ul class="list news-items">${(n.items || []).map((it) => `
      <li>${chip(it.label)}<span class="what"><a href="${F.esc(it.link)}" target="_blank" rel="noopener noreferrer">${F.esc(it.title)}</a>
        <span class="sub">${F.esc(it.publisher)}${it.published ? " · " + F.esc(F.dateLabel(it.published)) : ""}${it.reason ? " · " + F.esc(it.reason) : ""}</span></span></li>`).join("")}
    </ul>
    <p class="small muted">Provider: ${F.esc(n.provider)}. Exchange filings are scored by category (orders, buybacks, defaults…), headlines
      with a keyword list, so the weight stays small. ${n.weight_multiplier != null && n.weight_multiplier !== 1 ? `Its weight is ${F.num(n.weight_multiplier, 2)}x, from how well past news scores predicted prices (see Alerts).` : "Its weight adjusts once enough past news scores have been checked against prices (see Alerts)."}
      To plug in your LLM, implement <code>score_with_llm</code> in <code>backend/app/news/llm_provider.py</code> and start with
      <code>NEWS_PROVIDER=llm</code>.</p>`;
}

function renderPriceTable(d) {
  const c = d.chart;
  const m = (arr) => new Map(arr.map((p) => [p.time, p.value]));
  const ema = m(c.ema20), s50 = m(c.sma50), s200 = m(c.sma200), rsi = m(c.rsi);
  const pats = new Map();
  d.patterns.forEach((p) => pats.set(p.date, [...(pats.get(p.date) || []), `${p.direction > 0 ? "▲" : "▼"} ${p.name}`]));
  const rows = c.candles.slice(-120).reverse();
  $("#price-table").innerHTML = `<table class="data"><thead><tr><th>Date</th><th class="r">Open</th><th class="r">High</th><th class="r">Low</th>
    <th class="r">Close</th><th class="r">Volume</th><th class="r">EMA 20</th><th class="r">SMA 50</th><th class="r">SMA 200</th><th class="r">RSI</th><th>Patterns</th></tr></thead>
    <tbody>${rows.map((b) => `<tr><td>${b.time}</td><td class="r">${F.num(b.open)}</td><td class="r">${F.num(b.high)}</td><td class="r">${F.num(b.low)}</td>
      <td class="r">${F.num(b.close)}</td><td class="r">${F.compact(b.volume)}</td><td class="r">${F.num(ema.get(b.time))}</td>
      <td class="r">${F.num(s50.get(b.time))}</td><td class="r">${F.num(s200.get(b.time))}</td><td class="r">${F.num(rsi.get(b.time), 1)}</td>
      <td>${F.esc((pats.get(b.time) || []).join(", "))}</td></tr>`).join("")}</tbody></table>`;
}

// ---------------------------------------------------------------- chart toggles
document.querySelectorAll("#chart-toggles input[data-t]").forEach((cb) => cb.addEventListener("change", () => {
  state.toggles[cb.dataset.t] = cb.checked;
  renderCharts();
}));
$("#price-table-btn").addEventListener("click", (e) => {
  const t = $("#price-table");
  t.hidden = !t.hidden;
  e.target.setAttribute("aria-expanded", String(!t.hidden));
  e.target.textContent = t.hidden ? "Table view" : "Hide table";
  if (!t.hidden && state.data) renderPriceTable(state.data);
});

// ---------------------------------------------------------------- routing
const VIEWS = { scan: renderScan, rank: renderRank, paper: renderPaper, portfolio: renderPortfolio, journal: renderJournal, alerts: renderAlerts };

function showView(view) {
  document.querySelectorAll("#nav a").forEach((a) => a.setAttribute("aria-current", a.dataset.view === view ? "page" : "false"));
  $("#analyze-view").hidden = view !== "analyze";
  $("#view").hidden = view === "analyze";
  if (view === "analyze") stopPolling();
}

function route() {
  const hash = location.hash || "";
  const m = hash.match(/^#\/(\w+)/);
  const view = m && VIEWS[m[1]] ? m[1] : "analyze";
  showView(view);
  $("#status").innerHTML = "";
  if (view !== "analyze") {
    document.title = `${view[0].toUpperCase() + view.slice(1)} · Signal Desk`;
    VIEWS[view]($("#view"));
    return;
  }
  const params = new URLSearchParams(hash.slice(1));
  if (params.get("h")) setHorizon(params.get("h"));
  const q = params.get("q");
  if (q && hash !== state.hash) { input.value = q; analyze(q); }
  else if (state.data) document.title = `${state.data.symbol}: ${state.data.verdict.action} · Signal Desk`;
}
window.addEventListener("hashchange", route);
route();
