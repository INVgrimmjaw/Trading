"""Daily alerts: compare today's scan with yesterday's and tell you what changed.

For stocks you hold or watch:
  * close above yesterday's buy trigger (with a volume note)
  * close below yesterday's sell trigger
  * verdict changed (e.g. HOLD -> BUY)
For stocks you hold, also:
  * close below the trailing stop (22-day high minus 3 ATR)
  * quarterly results due within 3 trading days
For index lists (Nifty 50 etc.) only a new STRONG BUY is reported, to keep it quiet.

State between runs: userdata/daily_state.json. Every alert is appended to
userdata/alerts.jsonl. One summary notification per run: a Windows toast and,
if TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID are set, a Telegram message.
"""
import os
import subprocess
import sys
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Set

import requests

from . import config, userdata

STATE = "daily_state.json"
LOG = "alerts.jsonl"
RESULTS_WARN_DAYS = 3
# PowerShell's own AppUserModelID: lets a script raise a toast without registering an app.
TOAST_APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"


def _alert(kind: str, row: Dict[str, Any], text: str, level: str = "info") -> Dict[str, Any]:
    return {"time": datetime.now().isoformat(timespec="seconds"), "kind": kind, "level": level,
            "symbol": row["symbol"], "name": row.get("name"), "price": row.get("price"),
            "as_of": row.get("as_of"), "text": text}


def evaluate(rows: Iterable[Dict[str, Any]], prev: Dict[str, Any], held: Set[str], watched: Set[str]
             ) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for row in rows:
        sym = row["symbol"]
        p = prev.get(sym)
        mine = sym in held or sym in watched
        px = row["price"]
        if p and p.get("as_of") == row.get("as_of"):
            continue   # same bar as last run: nothing new
        if mine and p:
            bt = (p.get("buy_trigger") or {}).get("price")
            if bt and p.get("price") is not None and p["price"] <= bt < px:
                vol = row.get("vol_ratio") or 0
                note = (f" on {vol:.1f}x average volume" if vol >= 1.2
                        else " but on below-average volume (weaker signal)")
                out.append(_alert("buy_trigger", row, f"closed at {px:.2f}, above its buy trigger {bt:.2f}{note}",
                                  "action"))
            st = (p.get("sell_trigger") or {}).get("price")
            if st and p.get("price") is not None and p["price"] >= st > px:
                out.append(_alert("sell_trigger", row, f"closed at {px:.2f}, below its sell trigger {st:.2f}",
                                  "warning"))
            if p.get("action") and p["action"] != row["action"]:
                out.append(_alert("verdict", row, f"verdict changed {p['action']} -> {row['action']} "
                                                  f"(score {row['score']:+.0f})",
                                  "action" if "BUY" in row["action"] else "info"))
        if sym in held:
            trail = (p or {}).get("trailing")
            if trail and px < trail and (p or {}).get("price", px + 1) >= trail:
                out.append(_alert("trailing_stop", row, f"closed at {px:.2f}, below the trailing stop "
                                                        f"{trail:.2f} (22-day high minus 3 ATR)", "warning"))
            rd = row.get("results_date")
            if rd and rd != (p or {}).get("results_alerted"):
                from .data.events import business_days_until
                days = business_days_until(rd)
                if 0 <= days <= RESULTS_WARN_DAYS:
                    out.append(_alert("results", row, f"quarterly results due {rd} "
                                                      f"({'today' if days == 0 else f'in {days} trading days'})",
                                      "warning"))
                    row["_results_alerted"] = rd
        elif not mine and p and row["action"] == "STRONG BUY" and p.get("action") != "STRONG BUY":
            out.append(_alert("strong_buy", row, f"new STRONG BUY (score {row['score']:+.0f}, "
                                                 f"confidence {row.get('confidence_label', '')})", "action"))
    return out


def next_state(rows: Iterable[Dict[str, Any]], prev: Dict[str, Any]) -> Dict[str, Any]:
    state = dict(prev)
    for r in rows:
        old = prev.get(r["symbol"], {})
        state[r["symbol"]] = {k: r.get(k) for k in ("as_of", "price", "action", "score", "buy_trigger",
                                                     "sell_trigger", "trailing")}
        state[r["symbol"]]["results_alerted"] = r.pop("_results_alerted", None) or old.get("results_alerted")
    return state


def summary_text(alerts: List[Dict[str, Any]], limit: int = 8) -> str:
    lines = [f"{a['symbol'].split('.')[0]}: {a['text']}" for a in alerts[:limit]]
    if len(alerts) > limit:
        lines.append(f"... and {len(alerts) - limit} more")
    return "\n".join(lines)


def toast(title: str, body: str) -> bool:
    """Windows notification via PowerShell's WinRT bridge. Returns False off Windows or on failure."""
    if sys.platform != "win32" or not config.DESKTOP_NOTIFICATIONS:
        return False
    script = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, "
        "ContentType = WindowsRuntime] > $null;"
        "$t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
        "[Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
        "$x = $t.GetElementsByTagName('text');"
        "$x.Item(0).AppendChild($t.CreateTextNode($env:SD_TITLE)) > $null;"
        "$x.Item(1).AppendChild($t.CreateTextNode($env:SD_BODY)) > $null;"
        "$n = [Windows.UI.Notifications.ToastNotification]::new($t);"
        f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{TOAST_APP_ID}').Show($n)"
    )
    env = {**os.environ, "SD_TITLE": title[:120], "SD_BODY": body[:600]}
    try:
        r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-Command", script], env=env, capture_output=True, timeout=30,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def telegram(text: str) -> Optional[bool]:
    """Send to your Telegram chat. None if not configured."""
    if not (config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_CHAT_ID):
        return None
    try:
        r = requests.post(f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage",
                          json={"chat_id": config.TELEGRAM_CHAT_ID, "text": text[:4000]}, timeout=15)
        return r.ok
    except requests.RequestException:
        return False


def notify(alerts: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not alerts:
        return {"toast": None, "telegram": None}
    n = len(alerts)
    title = f"Signal Desk: {n} alert{'s' if n != 1 else ''}"
    body = summary_text(alerts)
    return {"toast": toast(title, body), "telegram": telegram(f"{title}\n{body}")}


def run(rows: List[Dict[str, Any]], held: Set[str], watched: Set[str], send: bool = True) -> Dict[str, Any]:
    """Evaluate, log, notify and save state. Returns {alerts, notified}."""
    with userdata.locked():
        prev = userdata.read_json(STATE, {})
        found = evaluate(rows, prev, held, watched)
        userdata.write_json(STATE, next_state(rows, prev))
        userdata.append_jsonl(LOG, found)
    notified = notify(found) if send else {"toast": None, "telegram": None}
    return {"alerts": found, "notified": notified}


def recent(limit: int = 200) -> List[Dict[str, Any]]:
    return userdata.read_jsonl(LOG)[::-1][:limit]


def test() -> Dict[str, Any]:
    title, body = "Signal Desk test", "Notifications are working. Daily alerts will look like this."
    return {"toast": toast(title, body), "telegram": telegram(f"{title}\n{body}")}
