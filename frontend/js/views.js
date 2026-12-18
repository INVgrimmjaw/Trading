// Scanner, Portfolio, Journal and Alerts views. Each renders into the #view section.
import * as F from "./format.js";

const api = async (path, opts = {}) => {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(body.detail || `Request failed (${r.status})`);
  return body;
};
const tagClass = (a) => (a.includes("BUY") ? "bull" : a.includes("SELL") ? "bear" : "neutral");
const verdictTag = (a) => `<span class="tag ${tagClass(a)}">${F.esc(a)}</span>`;
const analyzeLink = (sym, h, label) => `<a href="#q=${encodeURIComponent(sym)}&h=${h || "swing"}">${F.esc(label || sym)}</a>`;
const cur = (row) => { F.setCurrency(row.currency || (/\.(NS|BO)$/.test(row.symbol) ? "INR" : "USD")); };
const HORIZONS = [["short", "Short · 5d"], ["swing", "Swing · 10d"], ["position", "Positional · 30d"]];
let pollTimer = null;
const stopPolling = () => { if (pollTimer) clearInterval(pollTimer); pollTimer = null; };

// ---------------------------------------------------------------- scanner
const scanState = { list: localStorage.getItem("scanList") || "watchlist", horizon: "swing", filter: "all", news: true };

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
  const rows = res.rows.filter((r) => f === "all" || (f === "buy" ? r.action.includes("BUY") : f === "sell" ? r.action.includes("SELL") : r.action === "HOLD"));
  const s = res.summary || {};
  box.innerHTML = `
    <div class="card-head"><h2>Results</h2>
      <span class="small muted">${F.esc(res.list)} · ${F.esc(res.horizon)} · finished ${F.esc(res.finished.replace("T", " "))} · ${res.count} stocks${res.errors.length ? ` · ${res.errors.length} failed` : ""}</span></div>
    <div class="toolbar">
      ${Object.entries(s).map(([a, n]) => `<span class="tag ${tagClass(a)}">${F.esc(a)} ${n}</span>`).join(" ")}
      <label style="margin-left:auto">Show <select id="sc-filter">
        ${[["all", "All"], ["buy", "Buy only"], ["hold", "Hold only"], ["sell", "Sell only"]].map(([k, l]) => `<option value="${k}" ${k === f ? "selected" : ""}>${l}</option>`).join("")}</select></label>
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
    return `<tr><td>${analyzeLink(h.symbol, "swing", h.symbol.replace(/\.(NS|BO)$/, ""))}<div class="small muted">${F.esc((h.name || "").slice(0, 30))}</div></td>
      <td>${F.esc(h.source)}</td><td class="r">${F.num(h.qty, 0)}</td><td class="r">${F.price(h.avg_price)}</td><td class="r">${F.price(ltp)}</td>
      <td class="r ${pl >= 0 ? "up-text" : "down-text"}">${F.pct(pl, 1, true)}</td>
      <td>${s ? verdictTag(s.action) : "<span class='muted small'>not scanned</span>"}</td>
      <td class="r">${s ? F.price(s.trailing) : "–"}${belowTrail ? ' <span class="flag warn">below</span>' : ""}</td>
      <td>${s && s.results_date ? F.esc(F.dateLabel(s.results_date)) : "–"}</td>
      <td>${h.source === "manual" ? `<button type="button" class="link-btn" data-rm="${F.esc(h.symbol)}">Remove</button>` : ""}</td></tr>`;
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
      const { job } = await api("/api/scan", { method: "POST", body: JSON.stringify({ list: "holdings", horizon: "swing", news: true }) });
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
  el.innerHTML = `
    <div class="grid two">
    <article class="card">
      <div class="card-head"><h2>Daily job</h2>
        <div class="toolbar" style="margin:0"><button class="btn-primary" id="al-run" type="button">Run now</button>
        <button class="btn" id="al-test" type="button">Test notification</button></div></div>
      <p class="small">Each weekday evening the job refreshes NSE filings and delivery data, scans
        <b>${b.daily.lists.map(F.esc).join(", ")}</b> on the <b>${F.esc(b.daily.horizon)}</b> horizon, compares with the previous run, sends one
        summary, scores the journal and re-measures the news score.</p>
      <p class="small muted">Last run: ${last ? `${F.esc(last.started.replace("T", " "))} · ${last.alerts ?? 0} alerts` : "never"}</p>
      <div>${steps}</div>
      <p class="small muted">Notifications: desktop ${b.notifications.desktop ? "on" : "off"}, Telegram ${b.notifications.telegram ? "on" : "not set up"}.
        Schedule it with <code>schedule_daily.ps1</code> in the project folder (see README).</p>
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

export { stopPolling };
