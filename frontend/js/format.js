// Formatting and small DOM helpers shared by the views.

let currency = "";

export function setCurrency(code) { currency = code || ""; }

export function price(v, digits) {
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  const d = digits ?? (Math.abs(v) >= 1000 ? 1 : 2);
  const s = v.toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });
  const sym = { INR: "₹", USD: "$", EUR: "€", GBP: "£", JPY: "¥" }[currency];
  return sym ? sym + s : (currency ? `${s} ${currency}` : s);
}

export function num(v, d = 2) {
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  return v.toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });
}

export function pct(v, d = 1, sign = false) {
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  const s = (v * 100).toFixed(d) + "%";
  return sign && v > 0 ? "+" + s : s;
}

export function pp(v, d = 1) {  // percentage points
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  const s = (v * 100).toFixed(d);
  return (v > 0 ? "+" : "") + s + " pp";
}

export function signed(v, d = 0) {
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  return (v > 0 ? "+" : "") + v.toFixed(d);
}

export function compact(v) {
  if (!v) return "0";
  return Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 }).format(v);
}

export function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

export function dir(v) { return v > 0 ? "bull" : v < 0 ? "bear" : "flat"; }
export function arrow(v) { return v > 0 ? "▲" : v < 0 ? "▼" : "–"; }

export function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

export function withAlpha(hex, a) {
  const h = hex.replace("#", "");
  const n = parseInt(h.length === 3 ? h.split("").map((c) => c + c).join("") : h, 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${a})`;
}

export function dateLabel(iso) {
  if (!iso) return "";
  const d = new Date(iso.length === 10 ? iso + "T00:00:00" : iso);
  return d.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "2-digit" });
}
