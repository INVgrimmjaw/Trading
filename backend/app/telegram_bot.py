"""Telegram commands: ask Signal Desk from your phone.

    /a TCS [5d|10d|30d]   full verdict and trade plan (also: just send "TCS")
    /watch TCS            add to the watchlist      /unwatch TCS   remove
    /watchlist            the watchlist with the last scanned verdicts
    /rank [n]             top of the momentum ranking
    /paper                paper-trading accounts
    /alerts               the latest alerts
    /help

Only messages from TELEGRAM_CHAT_ID are answered; everything else is ignored.
The bot long-polls Telegram (no public URL or webhook needed). It runs inside
the web server when TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are set, or on its own:

    python -m app.telegram_bot            # run the bot
    python -m app.telegram_bot --whoami   # print the chat id of your recent messages (setup)
"""
import argparse
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional

import requests

from . import config, userdata

API = "https://api.telegram.org/bot{token}/{method}"
OFFSET_FILE = "telegram_offset.json"
POLL_TIMEOUT = 50
HORIZON_WORDS = {"5d": "short", "short": "short", "10d": "swing", "swing": "swing", "30d": "position",
                 "position": "position", "positional": "position"}
_running = {"thread": None}


def _call(method: str, payload: Optional[Dict[str, Any]] = None, timeout: int = 20) -> Dict[str, Any]:
    r = requests.post(API.format(token=config.TELEGRAM_BOT_TOKEN, method=method), json=payload or {},
                      timeout=timeout)
    data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code == 409:
        raise RuntimeError("another copy of the bot is already polling this token")
    if not data.get("ok"):
        raise RuntimeError(f"Telegram {method} failed: {data.get('description') or r.status_code}")
    return data


def send(chat_id: str, text: str) -> None:
    for i in range(0, len(text), 3900):
        _call("sendMessage", {"chat_id": chat_id, "text": text[i:i + 3900], "disable_web_page_preview": True})


# --------------------------------------------------------------------------- formatting
def _fmt(x: Optional[float], d: int = 2) -> str:
    return "-" if x is None else f"{x:,.{d}f}"


def format_analysis(r: Dict[str, Any]) -> str:
    v, p, pr = r["verdict"], r["plan"], r["price"]
    lp = p["long"]
    lines = [f"{r['symbol']} - {r.get('name', '')}",
             f"{v['action']}  score {v['score']:+.0f}  confidence {v['confidence_label']}",
             f"Price {_fmt(pr['last'])} ({pr['change_pct'] * 100:+.1f}%)  {r['horizon']['label']}",
             v.get("summary", "")]
    tr = v.get("track_record")
    if tr:
        lines.append(f"Track record of {tr['action']}: {tr['hit_rate'] * 100:.0f}% {tr['measures']} "
                     f"vs {tr['base_rate'] * 100:.0f}% base rate")
    if "BUY" in v["action"] or v["action"] == "HOLD":
        lines += ["", "Long plan:",
                  f"  Entry {_fmt(lp['entry_zone'][0])} - {_fmt(lp['entry_zone'][1])}",
                  f"  Stop  {_fmt(lp['stop_loss'])}"]
        for i, t in enumerate(lp.get("targets") or [], 1):
            lines.append(f"  T{i}    {_fmt(t['price'])}" + (f" ({t['rr']:.1f}R)" if t.get("rr") else ""))
    trig = p.get("triggers") or {}
    if trig.get("buy"):
        lines.append(f"Buy trigger: close above {_fmt(trig['buy']['price'])}")
    if trig.get("sell"):
        lines.append(f"Sell trigger: close below {_fmt(trig['sell']['price'])}")
    ts = (p.get("trailing_stop") or {}).get("long")
    if ts:
        lines.append(f"Trailing stop if held: {_fmt(ts)}")
    f = r.get("fundamentals") or {}
    if f.get("flags"):
        lines.append("Fundamentals: " + "; ".join(x["text"] for x in f["flags"]))
    ins = r.get("insider") or {}
    if ins.get("label") in ("buying", "selling"):
        lines.append(f"Insiders ({ins['days']}d): {ins['label']}")
    for w in v.get("warnings") or []:
        lines.append(f"! {w[:300]}")
    lines.append("\nNot financial advice.")
    return "\n".join(x for x in lines if x is not None)


def _row_line(r: Dict[str, Any]) -> str:
    return f"{r['symbol'].replace('.NS', '')}: {r['action']} {r['score']:+.0f} @ {_fmt(r['price'])}"


# --------------------------------------------------------------------------- commands
def handle(text: str, analyze: Optional[Callable[..., Dict[str, Any]]] = None) -> str:
    """Reply text for one message. `analyze` is engine.analyze (injectable for tests)."""
    from . import alerts, paper, ranking, scanner, watchlist
    from . import engine
    analyze = analyze or engine.analyze
    parts = (text or "").strip().split()
    if not parts:
        return "Send a stock name or /help."
    cmd = parts[0].lower().split("@")[0]
    args = parts[1:]
    if cmd in ("/start", "/help"):
        return __doc__.split("Only messages")[0].strip()
    if not cmd.startswith("/"):
        cmd, args = "/a", parts
    if cmd in ("/a", "/analyze"):
        if not args:
            return "Usage: /a TCS [5d|10d|30d]"
        horizon = config.DEFAULT_HORIZON
        if args[-1].lower() in HORIZON_WORDS:
            horizon = HORIZON_WORDS[args.pop().lower()]
        try:
            return format_analysis(analyze(" ".join(args), horizon, True))
        except Exception as e:
            return f"Could not analyse {' '.join(args)}: {e}"
    if cmd == "/watch" and args:
        from .data import market_data
        try:
            listing = market_data.resolve(" ".join(args))
        except Exception as e:
            return f"Not found: {e}"
        watchlist.add(listing["symbol"], listing.get("name", ""))
        return f"Added {listing['symbol']} to the watchlist."
    if cmd == "/unwatch" and args:
        sym = args[0].upper()
        if "." not in sym:
            sym += ".NS"
        watchlist.remove(sym)
        return f"Removed {sym}."
    if cmd == "/watchlist":
        items = watchlist.items()
        if not items:
            return "Your watchlist is empty. Add with /watch TCS."
        scan = scanner.latest("watchlist", config.DAILY_HORIZON) or {}
        rows = {r["symbol"]: r for r in scan.get("rows", [])}
        return "\n".join(_row_line(rows[w["symbol"]]) if w["symbol"] in rows else f"{w['symbol']}: not scanned yet"
                         for w in items)
    if cmd == "/rank":
        n = int(args[0]) if args and args[0].isdigit() else 10
        res = ranking.latest()
        if not res:
            return "No ranking yet. Open the Rank tab or wait for the daily job."
        lines = [f"Momentum ranking {res['list']} as of {res['as_of']} ({res['method']['description']}):"]
        for r in res["rows"][:n]:
            lines.append(f"{r['rank']:2d}. {r['symbol'].replace('.NS', '')}  {r['measure'] * 100:+.0f}%"
                         + ("  new" if r.get("new") else ""))
        return "\n".join(lines)
    if cmd == "/paper":
        s = paper.summary()["accounts"]
        lines = []
        for a in s.values():
            lines.append(f"{a['name']}\n  equity {_fmt(a['equity_now'], 0)} ({a['return'] * 100:+.1f}%), "
                         f"{len(a['open'])} open, {a['closed_count']} closed"
                         + (f", Nifty 50 {a['bench_return'] * 100:+.1f}% since start" if a.get("bench_return") is not None
                            else ""))
        return "\n".join(lines)
    if cmd == "/alerts":
        al = alerts.recent(10)
        return "\n".join(f"{a['symbol'].replace('.NS', '')}: {a['text']}" for a in al) or "No alerts yet."
    return "Unknown command. Send /help."


# --------------------------------------------------------------------------- polling
def poll_once(offset: Optional[int], analyze=None) -> Optional[int]:
    data = _call("getUpdates", {"offset": offset, "timeout": POLL_TIMEOUT, "allowed_updates": ["message"]},
                 timeout=POLL_TIMEOUT + 15)
    for u in data.get("result", []):
        offset = u["update_id"] + 1
        msg = u.get("message") or {}
        chat = str((msg.get("chat") or {}).get("id", ""))
        if chat != str(config.TELEGRAM_CHAT_ID):
            continue          # not you: ignore silently
        try:
            reply = handle(msg.get("text", ""), analyze)
        except Exception as e:
            reply = f"Error: {type(e).__name__}: {e}"
        try:
            send(chat, reply)
        except Exception:
            pass
    if data.get("result"):
        userdata.write_json(OFFSET_FILE, {"offset": offset})   # ignored messages are not fetched again
    return offset


def run_forever(stop: Optional[threading.Event] = None) -> None:
    offset = (userdata.read_json(OFFSET_FILE, {}) or {}).get("offset")
    backoff = 5
    while not (stop and stop.is_set()):
        try:
            offset = poll_once(offset)
            backoff = 5
        except Exception:
            time.sleep(backoff)
            backoff = min(backoff * 2, 300)


def enabled() -> bool:
    return bool(config.TELEGRAM_COMMANDS and config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_CHAT_ID)


def running() -> bool:
    t = _running["thread"]
    return bool(t and t.is_alive())


def start_background() -> bool:
    if not enabled() or _running["thread"]:
        return False
    t = threading.Thread(target=run_forever, daemon=True, name="telegram-bot")
    t.start()
    _running["thread"] = t
    return True


def whoami() -> List[Dict[str, Any]]:
    """Recent chats that messaged the bot (to find your TELEGRAM_CHAT_ID)."""
    data = _call("getUpdates", {"timeout": 0})
    seen = {}
    for u in data.get("result", []):
        chat = (u.get("message") or {}).get("chat") or {}
        if chat.get("id") is not None:
            seen[chat["id"]] = {"chat_id": chat["id"], "name": chat.get("first_name") or chat.get("title"),
                                "username": chat.get("username")}
    return list(seen.values())


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Signal Desk Telegram bot")
    ap.add_argument("--whoami", action="store_true", help="print the chat ids that messaged the bot")
    a = ap.parse_args(argv)
    if not config.TELEGRAM_BOT_TOKEN:
        print("Set TELEGRAM_BOT_TOKEN in .env first (from @BotFather).")
        return 1
    if a.whoami:
        chats = whoami()
        print("\n".join(f"chat_id={c['chat_id']}  {c['name'] or ''} @{c['username'] or ''}" for c in chats)
              or "No messages yet: send your bot any message in Telegram, then run this again.")
        return 0
    if not config.TELEGRAM_CHAT_ID:
        print("Set TELEGRAM_CHAT_ID in .env (find it with --whoami).")
        return 1
    print("Bot running. Press Ctrl+C to stop.")
    try:
        run_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
