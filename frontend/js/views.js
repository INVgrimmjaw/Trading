// Scanner, Rank, Paper, Portfolio, Journal and Alerts views. Each renders into the #view section.
import * as F from "./format.js";
import { renderCompareChart } from "./charts.js";

const api = async (path, opts = {}) => {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(body.detail || `Request failed (${r.status})`);
  return body;
};
const tagClass = (a) => (a.includes("BUY") ? "bull" : a.includes("SELL") ? "bear" : "neutral");
const verdictTag = (a) => `<span class="tag ${tagClass(a)}">${F.esc(a)}</span>`;
const analyzeLink = (sym, h, label) => `<a href="#q=${encodeURIComponent(sym)}&h=${h || "position"}">${F.esc(label || sym)}</a>`;
const cur = (row) => { F.setCurrency(row.currency || (/\.(NS|BO)$/.test(row.symbol) ? "INR" : "USD")); };
const HORIZONS = [["short", "Short · 5d"], ["swing", "Swing · 10d"], ["position", "Positional · 30d"]];
let pollTimer = null;
const stopPolling = () => { if (pollTimer) clearInterval(pollTimer); pollTimer = null; };

// ---------------------------------------------------------------- scanner
const scanState = { list: localStorage.getItem("scanList") || "watchlist", horizon: "position", filter: "all", news: true };

export async function renderScan(el) {
  stopPolling();
  el.innerHTML = `<article class="card"><div class="card-head"><h2>Scanner</h2></div><p class="muted">Loading lists…</p></article>`;
  let lists = [];
  let watch = [];
  try {
    [lists, watch] = await Promise.all([api("/api/lists").then((b) => b.lists), api("/api/watchlist").then((b) => b.items)]);
  } catch (e) {
    el.innerHTML = `<div class="status error">${F.esc(e.message)}</div>`;
    return;
  }
  el.innerHTML = `
    <article class="card">
      <div class="card-head"><h2>Scanner</h2>
        <span class="small muted">Runs the full analysis on every stock in a list and ranks the verdicts.</span></div>
      <div class="toolbar">
        <label>List <select id="sc-list">${lists.map((l) => `<option value="${l.key}" ${l.key === scanState.list ? "selected" : ""}>${F.esc(l.label)} (${l.count})</option>`).join("")}</select></label>
        <label>Horizon <select id="sc-h">${HORIZONS.map(([k, l]) => `<option value="${k}" ${k === scanState.horizon ? "selected" : ""}>${l}</option>`).join("")}</select></label>
        <label class="check"><input type="checkbox" id="sc-news" ${scanState.news ? "checked" : ""}> Include news</label>
        <button class="btn-primary" id="sc-run" type="button">Run scan</button>
        <span id="sc-progress" class="small muted" aria-live="polite"></span>
      </div>
      <div id="sc-watch"></div>
    </article>
    <article class="card" id="sc-result"><p class="muted">Loading the last scan…</p></article>`;
  const paintWatch = () => {
    el.querySelector("#sc-watch").innerHTML = scanState.list !== "watchlist" ? "" : `
      <div class="watch-chips"><span class="small muted">Watchlist:</span>
        ${watch.map((w) => `<span class="wchip">${analyzeLink(w.symbol, scanState.horizon)}<button type="button" data-rm="${F.esc(w.symbol)}" aria-label="Remove ${F.esc(w.symbol)}">×</button></span>`).join("")
          || "<span class='small muted'>empty. Add stocks with ☆ Watch on any analysis.</span>"}</div>`;
    el.querySelectorAll("[data-rm]").forEach((b) => b.addEventListener("click", async () => {
      watch = (await api(`/api/watchlist/${encodeURIComponent(b.dataset.rm)}`, { method: "DELETE" })).items;
      paintWatch();
    }));
  };
  paintWatch();
  const loadLatest = async () => {
    const b = await api(`/api/scan/latest?list=${scanState.list}&horizon=${scanState.horizon}`);
    paintScan(el.querySelector("#sc-result"), b.result);
  };
  el.querySelector("#sc-list").addEventListener("change", (e) => {
    scanState.list = e.target.value; localStorage.setItem("scanList", scanState.list); paintWatch(); loadLatest();
  });
  el.querySelector("#sc-h").addEventListener("change", (e) => { scanState.horizon = e.target.value; loadLatest(); });
  el.querySelector("#sc-news").addEventListener("change", (e) => { scanState.news = e.target.checked; });
  el.querySelector("#sc-run").addEventListener("click", async () => {
    const btn = el.querySelector("#sc-run");
    const prog = el.querySelector("#sc-progress");
    btn.disabled = true;
    try {
      const { job } = await api("/api/scan", { method: "POST", body: JSON.stringify({ list: scanState.list, horizon: scanState.horizon, news: scanState.news }) });
      pollTimer = setInterval(async () => {
        try {
          const j = await api(`/api/scan/${job}`);
          prog.innerHTML = j.status === "running"
            ? `<span class="spinner"></span>${j.done} of ${j.total || "?"} analysed…` : "";
          if (j.status !== "running") {
            stopPolling();
            btn.disabled = false;
            if (j.status === "error") prog.textContent = j.error;
            else paintScan(el.querySelector("#sc-result"), j.result);
          }
        } catch (e) { stopPolling(); btn.disabled = false; prog.textContent = e.message; }
      }, 1200);
    } catch (e) { btn.disabled = false; prog.textContent = e.message; }
  });
  loadLatest().catch((e) => { el.querySelector("#sc-result").innerHTML = `<p class="muted">${F.esc(e.message)}</p>`; });
}

function paintScan(box, res) {
  if (!res) {
    box.innerHTML = `<div class="card-head"><h2>Results</h2></div><p class="muted">No scan of this list yet. Press <b>Run scan</b>.</p>`;
    return;
  }
  const f = scanState.filter;
  const rows = res.rows.filter((r) => f === "all" || (f === "buy" ? r.action.includes("BUY")
    : f === "buyok" ? r.action.includes("BUY") && r.fund_quality !== "weak"
      : f === "sell" ? r.action.includes("SELL") : r.action === "HOLD"));
  const s = res.summary || {};
  box.innerHTML = `
    <div class="card-head"><h2>Results</h2>
      <span class="small muted">${F.esc(res.list)} · ${F.esc(res.horizon)} · finished ${F.esc(res.finished.replace("T", " "))} · ${res.count} stocks${res.errors.length ? ` · ${res.errors.length} failed` : ""}</span></div>
    <div class="toolbar">
      ${Object.entries(s).map(([a, n]) => `<span class="tag ${tagClass(a)}">${F.esc(a)} ${n}</span>`).join(" ")}
      <label style="margin-left:auto">Show <select id="sc-filter">
        ${[["all", "All"], ["buy", "Buy only"], ["buyok", "Buy, fundamentals not weak"], ["hold", "Hold only"], ["sell", "Sell only"]].map(([k, l]) => `<option value="${k}" ${k === f ? "selected" : ""}>${l}</option>`).join("")}</select></label>
    </div>
    <div class="table-scroll" style="max-height:640px">
    <table class="data"><thead><tr><th>Stock</th><th class="r">Price</th><th class="r">Day</th><th>Verdict</th><th class="r">Score</th>
      <th>Confidence</th><th class="r">Entry zone</th><th class="r">Stop</th><th class="r">Target 1</th><th class="r">Buy trigger</th>
      <th class="r">Delivery</th><th>Flags</th></tr></thead>
    <tbody>${rows.map((r) => {
      cur(r);
      const flags = [
        r.results_date ? `<span class="flag ${r.results_in_horizon ? "warn" : ""}" title="Next quarterly results">results ${F.esc(F.dateLabel(r.results_date))}</span>` : "",
        r.news ? `<span class="senti ${r.news}">news ${r.news}</span>` : "",
        r.warnings ? `<span class="flag" title="Warnings on the analysis">${r.warnings} ⚠</span>` : "",
        r.fund_quality === "weak" ? `<span class="flag warn" title="${F.esc((r.fund_flags || []).join("; "))}">weak fundamentals</span>` : "",
        r.insider === "buying" || r.insider === "selling" ? `<span class="senti ${r.insider === "buying" ? "bullish" : "bearish"}" title="Open-market trades by promoters, directors and KMP, last 90 days">insiders ${r.insider}</span>` : "",
      ].join(" ");
      return `<tr><td>${analyzeLink(r.symbol, res.horizon, r.symbol.replace(/\.(NS|BO)$/, ""))}<div class="small muted">${F.esc((r.name || "").slice(0, 34))}</div></td>
        <td class="r">${F.price(r.price)}</td><td class="r ${r.change_pct >= 0 ? "up-text" : "down-text"}">${F.pct(r.change_pct, 1, true)}</td>
        <td>${verdictTag(r.action)}</td><td class="r">${F.signed(r.score)}</td><td>${F.esc(r.confidence_label)}</td>
        <td class="r">${F.price(r.entry_zone[0])} – ${F.price(r.entry_zone[1])}</td><td class="r">${F.price(r.stop)}</td><td class="r">${F.price(r.t1)}</td>
        <td class="r">${F.price(r.buy_trigger.price)}</td><td class="r">${r.delivery_pct != null ? F.num(r.delivery_pct, 0) + "%" : "–"}</td><td>${flags}</td></tr>`;
    }).join("") || `<tr><td colspan="12" class="muted">No stocks match.</td></tr>`}</tbody></table></div>
    ${res.errors.length ? `<details class="small muted" style="margin-top:8px"><summary>${res.errors.length} stocks could not be analysed</summary>
      ${res.errors.map((e) => `${F.esc(e.symbol)}: ${F.esc(e.error)}`).join("<br>")}</details>` : ""}
    <p class="small muted">Entry, stop and target are the long-side plan. Click a stock for the full analysis. Every verdict here is also recorded in the Journal.</p>`;
  box.querySelector("#sc-filter").addEventListener("change", (e) => { scanState.filter = e.target.value; paintScan(box, res); });
}

// ---------------------------------------------------------------- portfolio
export async function renderPortfolio(el, refresh = false) {
  stopPolling();
  el.innerHTML = `<article class="card"><div class="card-head"><h2>Portfolio</h2></div><p class="muted"><span class="spinner"></span>Loading holdings…</p></article>`;
  let b;
  try { b = await api(`/api/portfolio${refresh ? "?refresh=true" : ""}`); } catch (e) {
    el.innerHTML = `<div class="status error">${F.esc(e.message)}</div>`; return;
  }
  const scanRows = new Map(((b.scan && b.scan.rows) || []).map((r) => [r.symbol, r]));
  const ordersOn = !!(b.orders && b.orders.enabled);
  const a = b.angel;
  const angelLine = !a.configured
    ? "Angel One is not configured, so only manual holdings are shown. Add your API key to .env to import your demat holdings (read-only)."
    : a.error ? `Angel One holdings could not be loaded: ${F.esc(a.error)}. Showing the last list fetched, if any.`
      : `Angel One holdings imported (read-only) ${a.fetched ? "at " + new Date(a.fetched * 1000).toLocaleTimeString() : ""}.`;
  let invested = 0;
  let value = 0;
  const rows = b.items.map((h) => {
    const s = scanRows.get(h.symbol);
    const ltp = (s && s.price) || h.ltp || null;
    cur({ symbol: h.symbol, currency: s && s.currency });
    if (ltp) { invested += h.qty * h.avg_price; value += h.qty * ltp; }
    const pl = ltp ? ltp / h.avg_price - 1 : null;
    const belowTrail = s && s.trailing && ltp && ltp < s.trailing;
    return `<tr><td>${analyzeLink(h.symbol, b.horizon, h.symbol.replace(/\.(NS|BO)$/, ""))}<div class="small muted">${F.esc((h.name || "").slice(0, 30))}</div></td>
      <td>${F.esc(h.source)}</td><td class="r">${F.num(h.qty, 0)}</td><td class="r">${F.price(h.avg_price)}</td><td class="r">${F.price(ltp)}</td>
      <td class="r ${pl >= 0 ? "up-text" : "down-text"}">${F.pct(pl, 1, true)}</td>
      <td>${s ? verdictTag(s.action) : "<span class='muted small'>not scanned</span>"}</td>
      <td class="r">${s ? F.price(s.trailing) : "–"}${belowTrail ? ' <span class="flag warn">below</span>' : ""}</td>
      <td>${s && s.results_date ? F.esc(F.dateLabel(s.results_date)) : "–"}</td>
      <td>${h.source === "manual" ? `<button type="button" class="link-btn" data-rm="${F.esc(h.symbol)}">Remove</button>` : ""}
        ${ordersOn && h.source === "Angel One" ? `<button type="button" class="link-btn" data-stop="${F.esc(h.symbol)}" data-qty="${h.qty}"
          data-trig="${s ? ((s.trailing && ltp && s.trailing < ltp) ? s.trailing : (s.stop || "")) : ""}">Set stop…</button>` : ""}</td></tr>`;
  }).join("");
  el.innerHTML = `
    <article class="card">
      <div class="card-head"><h2>Portfolio</h2>
        <div class="toolbar" style="margin:0">
          <button type="button" class="btn" id="pf-refresh">Refresh holdings</button>
          <button type="button" class="btn-primary" id="pf-scan">Scan holdings</button>
          <span id="pf-progress" class="small muted" aria-live="polite"></span></div></div>
      <p class="small muted">${angelLine}</p>
      ${b.items.length ? `<div class="kpis">
        <div class="kpi"><div class="k">Holdings</div><div class="v">${new Set(b.items.map((h) => h.symbol)).size}</div></div>
        <div class="kpi"><div class="k">Invested</div><div class="v">${invested ? F.num(invested, 0) : "–"}</div><div class="s">${invested ? "rows with a known price" : "scan holdings to price them"}</div></div>
        <div class="kpi"><div class="k">Value</div><div class="v">${invested ? F.num(value, 0) : "–"}</div><div class="s">${invested ? F.pct(value / invested - 1, 1, true) : ""}</div></div></div>` : ""}
      <div class="table-scroll" style="max-height:560px">
      <table class="data"><thead><tr><th>Stock</th><th>Source</th><th class="r">Qty</th><th class="r">Avg price</th><th class="r">Last</th>
        <th class="r">P&amp;L</th><th>Verdict</th><th class="r">Trailing stop</th><th>Results</th><th></th></tr></thead>
      <tbody>${rows || `<tr><td colspan="10" class="muted">No holdings yet. Add one below or configure Angel One.</td></tr>`}</tbody></table></div>
      <p class="small muted">Verdict, trailing stop and results date come from the last holdings scan (${b.scan ? F.esc(b.scan.finished.replace("T", " ")) : "none yet"}).
        Values mix currencies if you hold stocks from several markets.</p>
    </article>
    ${ordersOn ? `<article class="card" id="pf-orders"><div class="card-head"><h2>Stop-loss orders on Angel One</h2>
      <span class="small muted">GTT rules: a SELL is sent to the exchange only if the price falls to the trigger.</span></div>
      <p class="muted small"><span class="spinner"></span>Loading…</p></article>` : ""}
    <article class="card">
      <div class="card-head"><h2>Add a holding by hand</h2><span class="small muted">For other brokers or markets. Stored only on this computer.</span></div>
      <form id="pf-form" class="toolbar">
        <label>Symbol <input name="symbol" required placeholder="INFY.NS or AAPL" size="14"></label>
        <label>Quantity <input name="qty" type="number" step="any" min="0" required size="8"></label>
        <label>Average price <input name="avg_price" type="number" step="any" min="0" required size="10"></label>
        <button class="btn-primary" type="submit">Add</button>
        <span id="pf-msg" class="small muted"></span>
      </form>
    </article>`;
  el.querySelector("#pf-refresh").addEventListener("click", () => renderPortfolio(el, true));
  el.querySelectorAll("[data-stop]").forEach((btn) => btn.addEventListener("click", () =>
    openStopDialog(btn.dataset.stop, +btn.dataset.trig || null, +btn.dataset.qty, () => renderPortfolio(el))));
  if (ordersOn) paintOrders(el.querySelector("#pf-orders"), () => renderPortfolio(el));
  el.querySelectorAll("[data-rm]").forEach((btn) => btn.addEventListener("click", async () => {
    await api(`/api/portfolio/${encodeURIComponent(btn.dataset.rm)}`, { method: "DELETE" });
    renderPortfolio(el);
  }));
  el.querySelector("#pf-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      await api("/api/portfolio", { method: "POST", body: JSON.stringify({ symbol: fd.get("symbol"), qty: +fd.get("qty"), avg_price: +fd.get("avg_price") }) });
      renderPortfolio(el);
    } catch (err) { el.querySelector("#pf-msg").textContent = err.message; }
  });
  el.querySelector("#pf-scan").addEventListener("click", async (e) => {
    e.target.disabled = true;
    const prog = el.querySelector("#pf-progress");
    try {
      const { job } = await api("/api/scan", { method: "POST", body: JSON.stringify({ list: "holdings", horizon: b.horizon || "position", news: true }) });
      pollTimer = setInterval(async () => {
        const j = await api(`/api/scan/${job}`).catch(() => ({ status: "error", error: "lost the scan job" }));
        prog.innerHTML = j.status === "running" ? `<span class="spinner"></span>${j.done} of ${j.total || "?"}…` : "";
        if (j.status !== "running") { stopPolling(); if (j.status === "error") prog.textContent = j.error; else renderPortfolio(el); }
      }, 1200);
    } catch (err) { e.target.disabled = false; prog.textContent = err.message; }
  });
}

// ---------------------------------------------------------------- journal
export async function renderJournal(el) {
  stopPolling();
  el.innerHTML = `<article class="card"><div class="card-head"><h2>Prediction journal</h2></div><p class="muted"><span class="spinner"></span>Loading…</p></article>`;
  let b;
  try { b = await api("/api/journal?limit=400"); } catch (e) { el.innerHTML = `<div class="status error">${F.esc(e.message)}</div>`; return; }
  const st = b.stats;
  el.innerHTML = `
    <article class="card">
      <div class="card-head"><h2>Prediction journal</h2>
        <div class="toolbar" style="margin:0"><button class="btn" id="jr-score" type="button">Score now</button><span id="jr-msg" class="small muted"></span></div></div>
      <p class="small muted">Every verdict you open or scan is recorded. Once its horizon has passed it is checked against what the price did,
        and BUY verdicts are replayed with the plan shown at the time (entry next open, stop-loss, first target, time limit).
        ${st.scored} scored, ${st.pending} waiting.</p>
      <table class="data"><thead><tr><th>Verdict</th><th class="r">Scored</th><th class="r">Right direction</th><th class="r">Avg move</th>
        <th class="r">Plan trades</th><th class="r">Plan avg R</th><th class="r">Plan win rate</th></tr></thead>
      <tbody>${st.by_action.map((a) => `<tr><td>${verdictTag(a.action)}</td><td class="r">${a.n}</td>
        <td class="r">${a.action === "HOLD" ? "–" : F.pct(a.hit_rate, 0)}</td><td class="r">${F.pct(a.avg_return, 2, true)}</td>
        <td class="r">${a.plan_trades || "–"}</td><td class="r">${a.plan_avg_r == null ? "–" : F.signed(a.plan_avg_r, 2)}</td>
        <td class="r">${F.pct(a.plan_win_rate, 0)}</td></tr>`).join("")}
        <tr><td class="muted">Base rate (price higher)</td><td class="r"></td><td class="r">${F.pct(st.base_up_rate, 0)}</td><td colspan="4"></td></tr></tbody></table>
      <p class="small muted">"Right direction": BUY followed by a higher price, SELL by a lower one, over the verdict's horizon. Compare with the base rate:
        in a rising market most BUYs look right by default.</p>
    </article>
    <article class="card">
      <div class="card-head"><h2>Do the extra checks help?</h2><span class="small muted">scored BUY verdicts only</span></div>
      <p class="small muted">The fundamentals and insider checks were not backtested. These tables measure them on your own record as it builds up;
        a few dozen verdicts per row are needed before a difference means much.</p>
      <div class="grid two">${[["Fundamentals", st.buys_by_fundamentals], ["Insider trades (90 days)", st.buys_by_insider]].map(([t, rows]) => `<div>
        <h3>${t}</h3><table class="data compact"><thead><tr><th>Group</th><th class="r">Scored</th><th class="r">Right direction</th><th class="r">Avg move</th></tr></thead>
        <tbody>${(rows || []).map((g) => `<tr><td>${F.esc(g.value)}</td><td class="r">${g.n}</td><td class="r">${F.pct(g.hit_rate, 0)}</td>
          <td class="r">${F.pct(g.avg_return, 2, true)}</td></tr>`).join("")}</tbody></table></div>`).join("")}</div>
    </article>
    <article class="card">
      <div class="card-head"><h2>Entries</h2><span class="small muted">newest first, last ${b.entries.length}</span></div>
      <div class="table-scroll" style="max-height:640px">
      <table class="data"><thead><tr><th>As of</th><th>Stock</th><th>Horizon</th><th>Verdict</th><th class="r">Score</th><th class="r">Price</th>
        <th class="r">Stop</th><th class="r">Target</th><th>Status</th><th class="r">Move</th><th class="r">Plan R</th><th>Source</th></tr></thead>
      <tbody>${b.entries.map((e) => {
        cur(e);
        const res = e.status === "scored"
          ? (e.hit === true ? '<span class="tag bull">right</span>' : e.hit === false ? '<span class="tag bear">wrong</span>' : '<span class="tag neutral">scored</span>')
          : '<span class="small muted">pending</span>';
        return `<tr><td>${F.esc(e.as_of)}</td><td>${analyzeLink(e.symbol, e.horizon, e.symbol.replace(/\.(NS|BO)$/, ""))}</td><td>${F.esc(e.horizon)}</td>
          <td>${verdictTag(e.action)}</td><td class="r">${F.signed(e.score)}</td><td class="r">${F.price(e.price)}</td>
          <td class="r">${F.price(e.stop)}</td><td class="r">${F.price(e.target)}</td><td>${res}</td>
          <td class="r">${e.fwd_return == null ? "–" : F.pct(e.fwd_return, 1, true)}</td>
          <td class="r">${e.plan_r == null ? "–" : F.signed(e.plan_r, 2) + ` <span class="small muted">${F.esc(e.plan_exit || "")}</span>`}</td>
          <td class="small muted">${F.esc(e.source)}</td></tr>`;
      }).join("") || `<tr><td colspan="12" class="muted">Nothing recorded yet. Analyse a stock or run a scan.</td></tr>`}</tbody></table></div>
    </article>`;
  el.querySelector("#jr-score").addEventListener("click", async (ev) => {
    ev.target.disabled = true;
    el.querySelector("#jr-msg").innerHTML = '<span class="spinner"></span>Scoring…';
    try { const r = await api("/api/journal/score", { method: "POST" }); el.querySelector("#jr-msg").textContent = `${r.scored} newly scored`; setTimeout(() => renderJournal(el), 800); } catch (e) { el.querySelector("#jr-msg").textContent = e.message; ev.target.disabled = false; }
  });
}

// ---------------------------------------------------------------- alerts
export async function renderAlerts(el) {
  stopPolling();
  el.innerHTML = `<article class="card"><div class="card-head"><h2>Alerts</h2></div><p class="muted"><span class="spinner"></span>Loading…</p></article>`;
  let b;
  try { b = await api("/api/alerts"); } catch (e) { el.innerHTML = `<div class="status error">${F.esc(e.message)}</div>`; return; }
  const last = b.last_run;
  const ns = b.news_stats || {};
  const steps = last ? Object.entries(last.steps).map(([k, v]) => `<span class="flag ${v.ok ? "" : "warn"}" title="${F.esc(v.error || (v.seconds + " s"))}">${F.esc(k)} ${v.ok ? "✓" : "✗"}</span>`).join(" ") : "";
  const levelTag = { action: "bull", warning: "bear", info: "neutral" };
  const tg = b.telegram_commands || {};
  const llm = b.llm || {};
  el.innerHTML = `
    <div class="grid two">
    <article class="card">
      <div class="card-head"><h2>Daily job</h2>
        <div class="toolbar" style="margin:0"><button class="btn-primary" id="al-run" type="button">Run now</button>
        <button class="btn" id="al-test" type="button">Test notification</button></div></div>
      <p class="small">Each weekday evening the job refreshes NSE filings, insider trades and delivery data, scans
        <b>${b.daily.lists.map(F.esc).join(", ")}</b> on the <b>${F.esc(b.daily.horizon)}</b> horizon, compares with the previous run, sends one
        summary, re-ranks momentum, updates the paper accounts, scores the journal and re-measures the news score.</p>
      <p class="small muted">Last run: ${last ? `${F.esc(last.started.replace("T", " "))} · ${last.alerts ?? 0} alerts` : "never"}</p>
      <div>${steps}</div>
      <p class="small muted">Notifications: desktop ${b.notifications.desktop ? "on" : "off"}, Telegram ${b.notifications.telegram ? "on" : "not set up"}.
        Schedule it with <code>schedule_daily.ps1</code> in the project folder (see README).</p>
      <p class="small muted">Telegram commands: ${tg.enabled ? (tg.running ? "listening. Send <code>/help</code> to your bot." : "switched on; starts with the server.")
        : !b.notifications.telegram ? "need TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env." : "switched off (TELEGRAM_COMMANDS=0)."}
        News reader: ${llm.provider === "llm" ? `${F.esc(llm.label)} (${F.esc(llm.model)})${!llm.credentials
          ? `, but no API key is set, so keyword scoring is used. Add <code>${F.esc(llm.key_name)}</code> to .env`
          : `, ${llm.cached_scores} headlines scored so far${llm.rate_limited_for ? `; rate limit reached, keyword scoring for the next ${Math.ceil(llm.rate_limited_for / 60)} min` : ""}`}`
          : "keyword scoring of filings and headlines (set NEWS_PROVIDER=llm to let an LLM read them)"}.</p>
      <p class="small" id="al-msg" aria-live="polite"></p>
    </article>
    <article class="card">
      <div class="card-head"><h2>Is the news score useful?</h2></div>
      <p class="small">News scores are logged with every analysis and checked ${ns.horizon_days || 10} trading days later.
        ${ns.n ? `So far <b>${ns.n}</b> bullish/bearish readings: right ${F.pct(ns.hit_rate, 0)} of the time vs ${F.pct(ns.expected, 0)} expected by chance (edge ${F.pp(ns.edge)}).`
          : "No readings have been checked yet."}</p>
      <div class="kpis"><div class="kpi"><div class="k">Logged</div><div class="v">${ns.logged ?? 0}</div></div>
        <div class="kpi"><div class="k">News weight multiplier</div><div class="v">${F.num(ns.multiplier ?? 1, 2)}x</div>
        <div class="s">${(ns.n || 0) < (ns.min_samples || 100) ? `stays 1x until ${ns.min_samples || 100} checked` : "from the measured edge"}</div></div></div>
    </article>
    </div>
    <article class="card">
      <div class="card-head"><h2>Recent alerts</h2></div>
      <ul class="list alert-list">${b.alerts.map((a) => `<li><span class="when">${F.esc(F.dateLabel(a.as_of || a.time))}</span>
        <span><span class="tag ${levelTag[a.level] || "neutral"}">${F.esc(a.kind.replace("_", " "))}</span></span>
        <span class="what"><b>${analyzeLink(a.symbol, b.daily.horizon, a.symbol.replace(/\.(NS|BO)$/, ""))}</b> ${F.esc(a.text)}</span></li>`).join("")
        || "<li class='muted empty-row'>No alerts yet. They appear after the daily job has run on two different days.</li>"}</ul>
    </article>`;
  const msg = el.querySelector("#al-msg");
  el.querySelector("#al-test").addEventListener("click", async () => {
    const r = await api("/api/alerts/test", { method: "POST" }).catch((e) => ({ error: e.message }));
    msg.textContent = r.error || `Desktop: ${r.toast ? "sent" : "not sent"}${r.telegram === null ? "" : `; Telegram: ${r.telegram ? "sent" : "failed"}`}`;
  });
  el.querySelector("#al-run").addEventListener("click", async (ev) => {
    ev.target.disabled = true;
    const r = await api("/api/alerts/run", { method: "POST" }).catch((e) => ({ reason: e.message }));
    msg.innerHTML = r.started ? '<span class="spinner"></span>Running the daily job. This takes a few minutes…' : F.esc(r.reason || "");
    pollTimer = setInterval(async () => {
      const s = await api("/api/alerts/status").catch(() => ({ running: false }));
      if (!s.running) { stopPolling(); renderAlerts(el); }
    }, 3000);
  });
}

// ---------------------------------------------------------------- Angel One stop-loss (GTT) orders
const angelToYahoo = (g) => `${String(g.tradingsymbol || "").replace(/-(EQ|BE|BZ|SM|ST)$/, "")}.${g.exchange === "BSE" ? "BO" : "NS"}`;

// Preview first, then a separate confirmation; nothing reaches Angel One before both.
export function openStopDialog(symbol, trigger, qty, onDone) {
  const short = symbol.replace(/\.(NS|BO)$/, "");
  const dlg = document.createElement("dialog");
  dlg.className = "order-dlg";
  dlg.setAttribute("aria-labelledby", "sl-title");
  dlg.innerHTML = `<h2 id="sl-title">Stop-loss for ${F.esc(short)} on Angel One</h2>
    <p class="small muted" style="margin:0">A GTT rule: Angel One keeps it for up to a year and sends a SELL limit order only if the price
      falls to the trigger. It can only sell shares you hold. Nothing is sent until you preview it and then confirm.</p>
    <form id="sl-form" novalidate>
      <label>Trigger price <input name="trigger" type="number" step="0.05" min="0" required value="${trigger ? (+trigger).toFixed(2) : ""}"></label>
      <label>Limit price <input name="limit" type="number" step="0.05" min="0" placeholder="1% below trigger"></label>
      <label>Quantity <input name="qty" type="number" step="1" min="1" value="${qty || ""}" placeholder="all you hold"></label>
    </form>
    <div class="preview" id="sl-out" aria-live="polite" hidden></div>
    <div class="actions">
      <button type="button" class="btn" id="sl-close">Close</button>
      <button type="button" class="btn" id="sl-preview">Preview</button>
      <button type="button" class="btn-danger" id="sl-place" disabled>Place stop-loss</button>
    </div>`;
  document.body.appendChild(dlg);
  const out = dlg.querySelector("#sl-out");
  const placeBtn = dlg.querySelector("#sl-place");
  const form = dlg.querySelector("#sl-form");
  let preview = null;
  let placed = false;
  const say = (html) => { out.hidden = false; out.innerHTML = html; };
  form.addEventListener("input", () => { preview = null; placeBtn.disabled = true; });
  dlg.querySelector("#sl-preview").addEventListener("click", async (ev) => {
    const fd = new FormData(form);
    const val = (k) => (fd.get(k) === "" ? null : +fd.get(k));
    if (!val("trigger")) { say("Enter a trigger price."); return; }
    ev.target.disabled = true;
    say('<span class="spinner"></span>Checking your holding and the last price…');
    try {
      preview = await api("/api/orders/stoploss/preview", { method: "POST",
        body: JSON.stringify({ symbol, trigger: val("trigger"), limit: val("limit"), qty: val("qty") }) });
      say(`${F.esc(preview.text)}<div class="small muted" style="margin-top:6px">You hold ${F.num(preview.holding_qty, 0)}; last price ${F.num(preview.ltp, 2)}.
        This preview expires in ${Math.round(preview.expires_in / 60)} minutes.</div>`);
      placeBtn.disabled = false;
    } catch (e) { preview = null; placeBtn.disabled = true; say(`<span class="down-text">${F.esc(e.message)}</span>`); }
    ev.target.disabled = false;
  });
  placeBtn.addEventListener("click", async () => {
    if (!preview) return;
    if (!window.confirm(`Send this order to Angel One?\n\n${preview.text}`)) return;
    placeBtn.disabled = true;
    say('<span class="spinner"></span>Sending to Angel One…');
    try {
      const r = await api("/api/orders/stoploss", { method: "POST", body: JSON.stringify({ preview_id: preview.preview_id, confirm: true }) });
      placed = true;
      say(`Placed. Angel One rule id <b>${F.esc(r.rule_id ?? "?")}</b>${r.message ? ` (${F.esc(r.message)})` : ""}. You can see and cancel it on the Portfolio page or in the Angel One app.`);
    } catch (e) { say(`<span class="down-text">Not placed: ${F.esc(e.message)}</span>`); }
    preview = null;
  });
  dlg.querySelector("#sl-close").addEventListener("click", () => dlg.close());
  dlg.addEventListener("close", () => { dlg.remove(); if (placed && onDone) onDone(); });
  dlg.showModal();
}

async function paintOrders(box, onChange) {
  if (!box) return;
  const head = box.querySelector(".card-head").outerHTML;
  let r;
  try { r = await api("/api/orders"); } catch (e) { r = { rules: [], error: e.message }; }
  const live = new Set(["NEW", "ACTIVE"]);
  const rows = (r.rules || []).map((g) => `<tr><td>${F.esc(g.tradingsymbol || "")}</td><td>${F.esc(g.transactiontype || "")}</td>
      <td class="r">${F.num(+g.qty, 0)}</td><td class="r">${F.num(+g.triggerprice, 2)}</td><td class="r">${F.num(+g.price, 2)}</td>
      <td>${F.esc(g.status || "")}</td><td class="small muted">${F.esc(String(g.createddate || "").slice(0, 16))}</td>
      <td>${live.has(String(g.status).toUpperCase()) ? `<button type="button" class="link-btn" data-cancel="${F.esc(g.id)}" data-sym="${F.esc(angelToYahoo(g))}">Cancel</button>` : ""}</td></tr>`).join("");
  box.innerHTML = `${head}
    ${r.error ? `<p class="small down-text">Could not load rules: ${F.esc(r.error)}</p>` : ""}
    <table class="data compact"><thead><tr><th>Symbol</th><th>Side</th><th class="r">Qty</th><th class="r">Trigger</th><th class="r">Limit</th>
      <th>Status</th><th>Created</th><th></th></tr></thead>
    <tbody>${rows || `<tr><td colspan="8" class="muted">No open GTT rules. Use "Set stop…" on an Angel One holding above.</td></tr>`}</tbody></table>
    <p class="small muted" id="pf-ord-msg" aria-live="polite">Every preview, order and cancellation is logged in userdata/orders.jsonl (no credentials).</p>`;
  box.querySelectorAll("[data-cancel]").forEach((b) => b.addEventListener("click", async () => {
    if (!window.confirm(`Cancel GTT rule ${b.dataset.cancel} for ${b.dataset.sym}?`)) return;
    b.disabled = true;
    try {
      await api(`/api/orders/${encodeURIComponent(b.dataset.cancel)}?symbol=${encodeURIComponent(b.dataset.sym)}`, { method: "DELETE" });
      onChange();
    } catch (e) { box.querySelector("#pf-ord-msg").textContent = e.message; b.disabled = false; }
  }));
}

// ---------------------------------------------------------------- momentum ranking
const rankState = { list: localStorage.getItem("rankList") || null, period: "oos" };
const PERIOD_LABEL = { fit: "Fit", validate: "Validate", oos: "Out of sample" };
const variantShort = { mom_12_1: "12-1 month", mom_6_1: "6-1 month", mom_3: "3 month", risk_adj_12_1: "12-1 risk-adjusted" };

export async function renderRank(el) {
  stopPolling();
  el.innerHTML = `<article class="card"><div class="card-head"><h2>Momentum ranking</h2></div><p class="muted"><span class="spinner"></span>Loading…</p></article>`;
  let lists = [];
  try { lists = (await api("/api/lists")).lists.filter((l) => /^nifty|^sensex|^bank/.test(l.key) || l.key === "watchlist"); } catch (e) { /* keep empty */ }
  const listKey = rankState.list || "nifty200";
  let b;
  try { b = await api(`/api/rank/latest?list=${encodeURIComponent(listKey)}`); } catch (e) {
    el.innerHTML = `<div class="status error">${F.esc(e.message)}</div>`; return;
  }
  const res = b.result;
  const rec = b.record;
  F.setCurrency("INR");
  const m = (res && res.method) || (rec && rec.chosen) || {};
  const pc = (v) => (v == null ? "–" : F.pct(v, 1, true));
  const rows = res ? res.rows.map((r) => `<tr class="${r.top ? "top-row" : ""}"><td class="r">${r.rank}</td>
      <td>${analyzeLink(r.symbol, "position", r.symbol.replace(/\.(NS|BO)$/, ""))}${r.new ? '<span class="new-badge">NEW</span>' : ""}
        <div class="small muted">${F.esc((r.name || "").slice(0, 32))}</div></td>
      <td class="small">${F.esc(r.industry || "")}</td><td class="r">${F.price(r.price)}</td>
      <td class="r"><b>${pc(r.measure)}</b></td>
      <td class="r">${pc(r.mom_12_1)}</td><td class="r">${pc(r.mom_6_1)}</td><td class="r">${pc(r.mom_3)}</td>
      <td class="r">${r.vol == null ? "–" : F.pct(r.vol, 0)}</td></tr>`).join("") : "";
  el.innerHTML = `
    <article class="card">
      <div class="card-head"><h2>Momentum ranking</h2>
        <div class="toolbar" style="margin:0">
          <label>List <select id="rk-list">${(lists.length ? lists : [{ key: listKey, label: listKey, count: "" }]).map((l) =>
            `<option value="${l.key}" ${l.key === listKey ? "selected" : ""}>${F.esc(l.label)}${l.count ? ` (${l.count})` : ""}</option>`).join("")}</select></label>
          <button type="button" class="btn-primary" id="rk-run">${res ? "Refresh ranking" : "Rank now"}</button>
          <span id="rk-progress" class="small muted" aria-live="polite"></span></div></div>
      <p class="small">Ranks the list by <b>${F.esc(m.description || m.variant || "momentum")}</b>${m.trend_filter ? ", only stocks above their 200-day average" : ""}.
        The rule: hold the top ${res ? res.top_n : (rec ? rec.top_n : 20)}, equal weight, and re-rank at each month end.
        ${res ? `Prices as of <b>${F.esc(res.as_of)}</b>; ${res.rows.length} of ${res.stocks} stocks ranked${res.excluded_by_trend ? `, ${res.excluded_by_trend} left out by the trend filter` : ""}.` : "No ranking yet for this list."}</p>
      ${res && res.dropped_from_top.length ? `<p class="small">Left the top ${res.top_n} since ${F.esc(res.last_month_end || "last month")}:
        ${res.dropped_from_top.map((s) => analyzeLink(s, "position", s.replace(/\.(NS|BO)$/, ""))).join(", ")}.</p>` : ""}
      ${res ? `<div class="table-scroll" style="max-height:620px">
      <table class="data"><thead><tr><th class="r">#</th><th>Stock</th><th>Industry</th><th class="r">Price</th>
        <th class="r" title="the measure used for the ranking">Ranking measure</th><th class="r">12-1 m</th><th class="r">6-1 m</th><th class="r">3 m</th><th class="r">Volatility</th></tr></thead>
      <tbody>${rows}</tbody></table></div>
      <p class="small muted">Highlighted rows are the current top ${res.top_n}; NEW marks stocks that were not in last month's top ${res.top_n}. 12-1 m is the
        12-month return skipping the latest month (6-1 m likewise). Volatility is annualised daily volatility.</p>` : ""}
    </article>
    ${rec ? rankRecordHtml(rec) : `<article class="card"><h2>Backtest</h2><p class="small muted">No backtest record found. Run <code>python -m app.ranking --backtest</code> in the backend folder.</p></article>`}`;
  el.querySelector("#rk-list").addEventListener("change", (e) => { rankState.list = e.target.value; localStorage.setItem("rankList", e.target.value); renderRank(el); });
  el.querySelector("#rk-run").addEventListener("click", async (e) => {
    e.target.disabled = true;
    const prog = el.querySelector("#rk-progress");
    try {
      const { job } = await api(`/api/rank?list=${encodeURIComponent(listKey)}`, { method: "POST" });
      pollTimer = setInterval(async () => {
        const j = await api(`/api/rank/${job}`).catch(() => ({ status: "error", error: "lost the ranking job" }));
        prog.innerHTML = j.status === "running" ? `<span class="spinner"></span>Loading prices ${j.done} of ${j.total || "?"}…` : "";
        if (j.status !== "running") { stopPolling(); if (j.status === "error") { prog.textContent = j.error; e.target.disabled = false; } else renderRank(el); }
      }, 1200);
    } catch (err) { e.target.disabled = false; prog.textContent = err.message; }
  });
  if (rec) wireRankRecord(el, rec);
}

function rankRecordHtml(rec) {
  const cr = rec.chosen_result || {};
  const s = rec.selection || {};
  const oos = cr.oos || {};
  const pc = (v) => (v == null ? "–" : F.pct(v, 1, true));
  const per = (k) => cr[k] || {};
  const lagged = oos.excess_cagr != null && oos.excess_cagr < 0;
  const name = (c) => `${variantShort[c.variant] || c.variant}${c.trend_filter ? " + trend filter" : ""}`;
  return `<article class="card">
      <div class="card-head"><h2>How well has this rule worked?</h2><span class="small muted">${rec.stocks} stocks of ${F.esc(rec.list)}, top ${rec.top_n}, monthly, ${F.pct(rec.cost_per_side, 2)} cost per side</span></div>
      <p class="small">Four measures, each with and without a trend filter, were tested on ${s.fit ? `${s.fit[0].slice(0, 4)}–${s.fit[1].slice(0, 4)}` : "the fit period"}.
        The best one there (<b>${F.esc(name(s.candidate || rec.chosen))}</b>) was ${s.adopted ? "kept because it also beat the list on" : "rejected because it did not beat the list on"}
        ${s.validate ? `${s.validate[0].slice(0, 4)}–${s.validate[1].slice(0, 4)}` : "the validation period"}${s.adopted ? "" : `, so the default (${F.esc(name(rec.chosen))}) is used`}.
        Since ${F.esc(rec.oos_start)} it has run without any further tuning.</p>
      <div class="status ${lagged ? "error" : ""}" style="max-width:none;margin:0 0 12px">
        ${oos.months ? `Out of sample (${oos.months} months): <b>${pc(oos.cagr)}</b> a year vs <b>${pc(oos.ew_cagr)}</b> for the whole list bought equally
          (${lagged ? "behind" : "ahead"} by ${F.pct(Math.abs(oos.excess_cagr), 1)} a year)${rec.nifty50_oos_total != null ? `; the Nifty 50 gained ${pc(rec.nifty50_oos_total)} in total over the same time` : ""}.
          ${lagged ? "The rule has lagged since it was chosen. Other measures did better over this stretch, but switching to them now would be picking with hindsight." : ""}` : "No out-of-sample months yet."}
      </div>
      <table class="data compact"><thead><tr><th>Period</th><th class="r">Months</th><th class="r">Return / yr</th><th class="r">List, equal weight</th><th class="r">Excess</th>
        <th class="r">Sharpe</th><th class="r">Worst drawdown</th><th class="r">Months ahead</th><th class="r">Turnover</th></tr></thead>
      <tbody>${["fit", "validate", "oos"].map((k) => `<tr><td>${PERIOD_LABEL[k]}</td><td class="r">${per(k).months ?? "–"}</td>
        <td class="r">${pc(per(k).cagr)}</td><td class="r">${pc(per(k).ew_cagr)}</td>
        <td class="r ${per(k).excess_cagr >= 0 ? "up-text" : "down-text"}">${pc(per(k).excess_cagr)}</td>
        <td class="r">${per(k).sharpe == null ? "–" : F.num(per(k).sharpe, 2)}</td><td class="r">${F.pct(per(k).max_dd, 0)}</td>
        <td class="r">${F.pct(per(k).months_beat_ew, 0)}</td><td class="r">${F.pct(per(k).avg_turnover, 0)}</td></tr>`).join("")}</tbody></table>
      <div class="toolbar" style="margin:12px 0 0"><span class="small muted">Growth of the rule vs the list:</span>
        <div class="seg" role="radiogroup" aria-label="Period" id="rk-period">${["fit", "validate", "oos"].map((k) =>
          `<button type="button" role="radio" data-p="${k}" aria-checked="${k === rankState.period}">${PERIOD_LABEL[k]}</button>`).join("")}</div></div>
      <div class="cmp-legend" id="rk-legend"></div>
      <div class="cmp-chart" id="rk-chart" role="img" aria-label="Cumulative return of the momentum rule and of the equal-weight list"></div>
      <details style="margin-top:12px"><summary class="small">Every measure tested (excess return a year over the list)</summary>
        <table class="data compact" style="margin-top:8px"><thead><tr><th>Measure</th><th class="r">Fit</th><th class="r">Validate</th><th class="r">Out of sample</th></tr></thead>
        <tbody>${(rec.candidates || []).map((c) => `<tr class="${c.variant === rec.chosen.variant && c.trend_filter === rec.chosen.trend_filter ? "top-row" : ""}">
          <td>${F.esc(name(c))}</td>${["fit", "validate", "oos"].map((k) => `<td class="r">${pc(c[k] && c[k].excess_cagr)}</td>`).join("")}</tr>`).join("")}</tbody></table></details>
      <p class="small muted">${F.esc(rec.survivorship_note || "")} That flatters every number above, the fit and validation years most.
        Momentum also tends to fall hardest when markets turn sharply.</p>
    </article>`;
}

function wireRankRecord(el, rec) {
  const draw = () => {
    const r = (rec.chosen_result || {})[rankState.period] || {};
    const startDay = { fit: (rec.selection.fit || [])[0], validate: (rec.selection.validate || [])[0], oos: rec.oos_start }[rankState.period];
    const curve = (r.curve || []).map((p) => ({ time: p.date, a: (p.value - 1) * 100, b: (p.ew - 1) * 100 }));
    if (curve.length && startDay && startDay < curve[0].time) curve.unshift({ time: startDay, a: 0, b: 0 });   // both start at 0%
    renderCompareChart(el.querySelector("#rk-chart"), el.querySelector("#rk-legend"), curve, [`Top ${rec.top_n} by momentum`, "Whole list, equal weight"]);
  };
  el.querySelectorAll("#rk-period [data-p]").forEach((btn) => btn.addEventListener("click", () => {
    rankState.period = btn.dataset.p;
    el.querySelectorAll("#rk-period [data-p]").forEach((x) => x.setAttribute("aria-checked", String(x === btn)));
    draw();
  }));
  draw();
}

// ---------------------------------------------------------------- paper trading
export async function renderPaper(el) {
  stopPolling();
  el.innerHTML = `<article class="card"><div class="card-head"><h2>Paper trading</h2></div><p class="muted"><span class="spinner"></span>Loading…</p></article>`;
  let b;
  try { b = await api("/api/paper"); } catch (e) { el.innerHTML = `<div class="status error">${F.esc(e.message)}</div>`; return; }
  F.setCurrency("INR");
  const set = b.settings;
  const acc = b.accounts;
  el.innerHTML = `
    <article class="card">
      <div class="card-head"><h2>Paper trading</h2>
        <div class="toolbar" style="margin:0"><button type="button" class="btn-primary" id="pp-update">Update now</button>
          <span id="pp-msg" class="small muted" aria-live="polite"></span></div></div>
      <p class="small">Two pretend accounts of ${F.num(set.capital, 0)} each follow the app's advice exactly, so you can see what it would have
        done with money before trusting it with yours. Nothing is sent to a broker. The daily job updates them each evening; trades fill at the next day's open
        with ${F.pct(set.cost_per_side, 2)} cost each way.</p>
      <ul class="small" style="margin:0 0 0 18px;padding:0">
        <li><b>Signals</b>: buys every <b>${F.esc(set.min_action)}</b> on the 30-day scan of ${F.esc(set.signal_list)}, risking ${F.num(set.risk_pct, 1)}% of equity per trade
          (at most ${set.max_positions} at once), and exits with the plan's stop, trailing stop, target and time limit.</li>
        <li><b>Momentum</b>: holds the top of the momentum ranking in equal weights and swaps once a month.</li></ul>
    </article>
    ${["signals", "momentum"].map((k) => acc[k] ? paperCardHtml(k, acc[k]) : "").join("")}`;
  for (const k of ["signals", "momentum"]) {
    const a = acc[k];
    if (!a) continue;
    const withB = a.equity.filter((p) => p.bench != null);
    const b0 = withB.length ? withB[0].bench : null;
    const curve = a.equity.map((p) => ({ time: p.date, a: (p.equity / a.start_capital - 1) * 100, b: b0 && p.bench ? (p.bench / b0 - 1) * 100 : null }));
    if (curve.length > 1) renderCompareChart(el.querySelector(`#pp-chart-${k}`), el.querySelector(`#pp-legend-${k}`), curve, [a.name || k, "Nifty 50"]);
  }
  const msg = el.querySelector("#pp-msg");
  el.querySelector("#pp-update").addEventListener("click", async (ev) => {
    ev.target.disabled = true;
    const r = await api("/api/paper/update", { method: "POST" }).catch((e) => ({ started: false, reason: e.message }));
    if (!r.started) { msg.textContent = r.reason || "Could not start."; ev.target.disabled = false; return; }
    msg.innerHTML = '<span class="spinner"></span>Updating from the latest scan and ranking…';
    pollTimer = setInterval(async () => {
      const s = await api("/api/paper/status").catch(() => ({ running: false, error: "lost the update" }));
      if (!s.running) { stopPolling(); if (s.error) { msg.textContent = s.error; ev.target.disabled = false; } else renderPaper(el); }
    }, 1500);
  });
  el.querySelectorAll("[data-reset]").forEach((btn) => btn.addEventListener("click", async () => {
    if (!window.confirm(`Reset the ${btn.dataset.reset} paper account? Its trades and history are deleted and it starts again with ${F.num(set.capital, 0)}.`)) return;
    await api(`/api/paper/reset?account=${btn.dataset.reset}`, { method: "POST" }).catch((e) => { msg.textContent = e.message; });
    renderPaper(el);
  }));
}

function paperCardHtml(k, a) {
  const short = (s) => F.esc(String(s).replace(/\.(NS|BO)$/, ""));
  const pend = a.pending_rebalance;
  const open = a.open.map((p) => {
    const pl = p.status === "open" && p.last && p.entry ? p.last / p.entry - 1 : null;
    return `<tr><td>${analyzeLink(p.symbol, "position", short(p.symbol))}</td>
      <td>${p.status === "pending" ? '<span class="flag">buys at next open</span>' : F.esc(p.entry_date || "")}</td>
      <td class="r">${p.qty ? F.num(p.qty, 0) : "–"}</td><td class="r">${F.price(p.entry)}</td><td class="r">${F.price(p.last)}</td>
      <td class="r ${pl >= 0 ? "up-text" : "down-text"}">${pl == null ? "–" : F.pct(pl, 1, true)}</td>
      ${k === "signals" ? `<td class="r">${F.price(p.stop || p.stop0)}</td><td class="r">${F.price(p.target)}</td>` : ""}</tr>`;
  }).join("");
  const closed = a.closed.slice(0, 40).map((c) => `<tr><td>${analyzeLink(c.symbol, "position", short(c.symbol))}</td>
      <td>${F.esc(c.entry_date || "")}</td><td>${F.esc(c.exit_date || "")}</td><td>${F.esc(c.reason || "")}</td>
      <td class="r">${F.price(c.entry)}</td><td class="r">${F.price(c.exit)}</td>
      <td class="r ${c.ret >= 0 ? "up-text" : "down-text"}">${F.pct(c.ret, 1, true)}</td>
      ${k === "signals" ? `<td class="r">${c.r == null ? "–" : F.signed(c.r, 2)}</td>` : ""}</tr>`).join("");
  const vsB = a.bench_return == null ? null : a.return - a.bench_return;
  return `<article class="card">
    <div class="card-head"><h2>${F.esc(a.name || k)}</h2>
      <div class="toolbar" style="margin:0"><span class="small muted">since ${F.esc(a.started || "")}</span>
        <button type="button" class="btn" data-reset="${k}">Reset</button></div></div>
    <div class="kpis">
      <div class="kpi"><div class="k">Equity</div><div class="v">${F.num(a.equity_now, 0)}</div><div class="s">cash ${F.num(a.cash, 0)}</div></div>
      <div class="kpi"><div class="k">Return</div><div class="v ${a.return >= 0 ? "up-text" : "down-text"}">${F.pct(a.return, 2, true)}</div>
        <div class="s">${a.bench_return == null ? "Nifty: not yet" : `Nifty ${F.pct(a.bench_return, 2, true)} since ${F.esc(a.bench_since || "")}`}</div></div>
      <div class="kpi"><div class="k">vs Nifty 50</div><div class="v">${vsB == null ? "–" : F.pp(vsB, 2)}</div></div>
      <div class="kpi"><div class="k">Closed trades</div><div class="v">${a.closed_count}</div>
        <div class="s">${a.win_rate == null ? "" : `${F.pct(a.win_rate, 0)} won`}${k === "signals" && a.avg_r != null ? ` · avg ${F.signed(a.avg_r, 2)} R` : ""}</div></div>
    </div>
    ${pend ? `<p class="small">Rebalance decided on ${F.esc(pend.decided)}: holds ${pend.target.length} stocks from the next open.</p>` : ""}
    ${a.equity.length > 1 ? `<div class="cmp-legend" id="pp-legend-${k}"></div><div class="cmp-chart" id="pp-chart-${k}" role="img"
      aria-label="${F.esc(a.name || k)} return compared with the Nifty 50"></div>` : `<p class="small muted">The chart appears after the account has been updated on two different days.</p>`}
    <h3 style="margin-top:14px">Open positions (${a.open.length})</h3>
    <div class="table-scroll" style="max-height:360px"><table class="data compact"><thead><tr><th>Stock</th><th>Bought</th><th class="r">Qty</th>
      <th class="r">Entry</th><th class="r">Last</th><th class="r">P&amp;L</th>${k === "signals" ? '<th class="r">Stop now</th><th class="r">Target</th>' : ""}</tr></thead>
      <tbody>${open || `<tr><td colspan="8" class="muted">None. ${k === "signals" ? "New positions come from the daily scan's STRONG BUY verdicts." : "Positions are bought after the first monthly ranking."}</td></tr>`}</tbody></table></div>
    <h3 style="margin-top:14px">Closed trades (${a.closed_count})</h3>
    <div class="table-scroll" style="max-height:360px"><table class="data compact"><thead><tr><th>Stock</th><th>In</th><th>Out</th><th>Why</th>
      <th class="r">Entry</th><th class="r">Exit</th><th class="r">Return</th>${k === "signals" ? '<th class="r">R</th>' : ""}</tr></thead>
      <tbody>${closed || `<tr><td colspan="8" class="muted">No closed trades yet.</td></tr>`}</tbody></table></div>
  </article>`;
}

export { stopPolling };
