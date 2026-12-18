"""Insider and promoter trades from NSE's public insider-trading feed.

Source: https://nsearchives.nseindia.com/content/RSS/InsiderTrading.xml lists the
latest SEBI (PIT) disclosures; each item links to the filing's XBRL file on
nsearchives (company symbol, person category, buy/sell, mode, shares, value).
New filings are fetched and merged into userdata/nse_insider.jsonl (one row per
disclosed transaction, kept INSIDER_KEEP_DAYS), so history builds up over time.

What counts: open-market purchases and sales by promoters, promoter group,
directors and key managerial personnel. ESOP allotments, gifts, inter-se
transfers and off-market moves say little about the insider's view and are kept
but not scored. Promoter pledges count as a negative, pledge releases as a mild
positive.

These scores are NOT backtested (the feed only covers recent filings); they enter
the verdict through the news layer, whose weight is measured by app/news/log.py.
"""
import re
import threading
import time
from collections import defaultdict
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from xml.etree import ElementTree

import requests

from .. import config, userdata

RSS_URL = "https://nsearchives.nseindia.com/content/RSS/InsiderTrading.xml"
ARCHIVE = "nse_insider.jsonl"
SEEN = "nse_insider_seen.json"
INSIDER_KEEP_DAYS = 180
FETCH_TTL = 15 * 60
MAX_FILES_PER_REFRESH = 150
FILE_GAP = 0.25           # seconds between XBRL downloads: be polite to NSE's archive
_lock = threading.Lock()
_state: Dict[str, Any] = {"fetched": 0.0, "items": None, "mtime": None}

# Person category -> how much their trades say about the business (insiders who run it count most).
CATEGORY_WEIGHT = [
    (re.compile(r"promoter", re.I), 1.0, "Promoter"),
    (re.compile(r"director", re.I), 0.8, "Director"),
    (re.compile(r"key managerial|kmp", re.I), 0.8, "KMP"),
    (re.compile(r"designated", re.I), 0.3, "Designated person"),
    (re.compile(r"employee", re.I), 0.3, "Employee"),
    (re.compile(r"relative", re.I), 0.3, "Relative of insider"),
]
BUY_SCORE, SELL_SCORE = 0.6, -0.3      # buying on the market is a stronger tell than selling
PLEDGE_SCORE, INVOKE_SCORE, REVOKE_SCORE = -0.3, -0.6, 0.2


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _num(s: Optional[str]) -> Optional[float]:
    try:
        return float(str(s).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _ts(s: str) -> Optional[float]:
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M"):
        try:
            return datetime.strptime(s.strip(), fmt).timestamp()
        except ValueError:
            continue
    return None


def parse_rss(xml_text: str) -> List[Dict[str, Any]]:
    """[{symbol, company, link, ts, regulation}] for each filing in the feed."""
    out = []
    root = ElementTree.fromstring(xml_text)
    for it in root.iter("item"):
        link = (it.findtext("link") or "").strip()
        desc = (it.findtext("description") or "").strip().split("|")
        if not link or len(desc) < 2 or not desc[0].strip():
            continue
        out.append({"symbol": desc[0].strip().upper(), "company": desc[1].strip(), "link": link,
                    "ts": _ts(it.findtext("pubDate") or ""),
                    "regulation": desc[3].strip() if len(desc) > 3 else "",
                    "revised": len(desc) > 2 and desc[2].strip().lower() == "revised"})
    return out


def parse_xbrl(xml_text: str) -> List[Dict[str, Any]]:
    """One row per disclosed transaction. Facts are grouped by their XBRL context."""
    root = ElementTree.fromstring(xml_text)
    by_ctx: Dict[str, Dict[str, str]] = defaultdict(dict)
    company: Dict[str, str] = {}
    for el in root.iter():
        ctx = el.attrib.get("contextRef")
        if ctx is None or el.text is None:
            continue
        name, val = _local(el.tag), el.text.strip()
        by_ctx[ctx][name] = val
        company.setdefault(name, val)
    rows = []
    for facts in by_ctx.values():
        if "CategoryOfPerson" not in facts and "SecuritiesAcquiredOrDisposedTransactionType" not in facts:
            continue
        rows.append({
            "symbol": (company.get("Symbol") or "").upper(),
            "company": company.get("NameOfTheCompany", ""),
            "filed": company.get("DateOfFiling", ""),
            "category": facts.get("CategoryOfPerson", ""),
            "person": facts.get("NameOfThePerson", ""),
            "instrument": facts.get("TypeOfInstrument", ""),
            "txn": facts.get("SecuritiesAcquiredOrDisposedTransactionType", ""),
            "mode": facts.get("ModeOfAcquisitionOrDisposal", ""),
            "qty": _num(facts.get("SecuritiesAcquiredOrDisposedNumberOfSecurity")),
            "value": _num(facts.get("SecuritiesAcquiredOrDisposedValueOfSecurity")),
            "date": facts.get("DateOfAllotmentAdviceOrAcquisitionOfSharesOrSaleOfSharesSpecifyToDate")
            or facts.get("DateOfAllotmentAdviceOrAcquisitionOfSharesOrSaleOfSharesSpecifyFromDate", ""),
            "post_pct": _num(facts.get("SecuritiesHeldPostAcquistionOrDisposalPercentageOfShareholding")),
        })
    return rows


def category_of(category: str) -> Tuple[float, str]:
    for pat, w, label in CATEGORY_WEIGHT:
        if pat.search(category or ""):
            return w, label
    return 0.3, (category or "Other").strip() or "Other"


def score_trade(row: Dict[str, Any]) -> Tuple[float, str]:
    """(score -1..1, short reason). 0 for trades that say nothing about the insider's view."""
    w, who = category_of(row.get("category", ""))
    txn = (row.get("txn") or "").lower()
    mode = (row.get("mode") or "").lower()
    if "invoc" in txn or "invoke" in txn:
        return INVOKE_SCORE * w, f"{who}'s pledged shares were invoked by the lender"
    if "revoc" in txn or "revoke" in txn or "release" in txn:
        return REVOKE_SCORE * w, f"{who} released a pledge"
    if "pledge" in txn or "pledge" in mode:
        return PLEDGE_SCORE * w, f"{who} pledged shares"
    if "market" not in mode or "off" in mode:
        return 0.0, f"{who}: {row.get('mode') or 'non-market transfer'} (not scored)"
    if txn.startswith("buy") or "purchase" in mode or "acqui" in txn:
        return BUY_SCORE * w, f"{who} bought on the open market"
    if txn.startswith("sell") or "sale" in mode or "dispos" in txn:
        return SELL_SCORE * w, f"{who} sold on the open market"
    return 0.0, f"{who}: {row.get('txn') or 'unknown transaction'} (not scored)"


def _fetch(url: str) -> str:
    r = requests.get(url, headers={"User-Agent": config.HTTP_USER_AGENT}, timeout=20)
    r.raise_for_status()
    return r.content.decode("utf-8", "replace")


def refresh(force: bool = False) -> int:
    """Fetch the feed (at most every 15 minutes) and download new filings. Returns new transactions."""
    with _lock:
        if not force and time.time() - _state["fetched"] < FETCH_TTL:
            return 0
        _state["fetched"] = time.time()
    feed = parse_rss(_fetch(RSS_URL))
    seen = set(userdata.read_json(SEEN, []))
    todo = [f for f in feed if f["link"] not in seen][:MAX_FILES_PER_REFRESH]
    new_rows: List[Dict[str, Any]] = []
    for i, f in enumerate(todo):
        if i:
            time.sleep(FILE_GAP)
        try:
            rows = parse_xbrl(_fetch(f["link"]))
        except Exception:
            continue          # retried on the next refresh
        for r in rows:
            r["symbol"] = r["symbol"] or f["symbol"]
            r["company"] = r["company"] or f["company"]
            r.update(link=f["link"], ts=f["ts"], regulation=f["regulation"], revised=f["revised"])
        new_rows += rows
        seen.add(f["link"])
    cutoff = time.time() - INSIDER_KEEP_DAYS * 86400
    with userdata.locked():
        old = userdata.read_jsonl(ARCHIVE)
        kept = [x for x in old if (x.get("ts") or 0) >= cutoff]
        if new_rows or len(kept) != len(old):
            userdata.write_jsonl(ARCHIVE, kept + new_rows)
        userdata.write_json(SEEN, sorted(seen)[-5000:])
    return len(new_rows)


def _archive() -> List[Dict[str, Any]]:
    p = userdata.path(ARCHIVE)
    mtime = p.stat().st_mtime if p.is_file() else None
    if _state["items"] is None or _state["mtime"] != mtime:
        _state["items"] = userdata.read_jsonl(ARCHIVE)
        _state["mtime"] = mtime
    return _state["items"]


def trades(symbol: str, days: int = 90) -> List[Dict[str, Any]]:
    """Scored insider transactions for one NSE stock, newest first."""
    if not symbol.upper().endswith(".NS"):
        return []
    try:
        refresh()
    except Exception:
        pass   # offline: archive only
    base = symbol.upper()[:-3]
    cutoff = time.time() - days * 86400
    out = []
    for x in _archive():
        if x.get("symbol") != base or (x.get("ts") or 0) < cutoff:
            continue
        s, why = score_trade(x)
        out.append({**x, "score": s, "reason": why, "who": category_of(x.get("category", ""))[1]})
    out.sort(key=lambda x: (x.get("ts") or 0, x.get("date") or ""), reverse=True)   # newest filing, newest trade
    return out


def summary(symbol: str, days: int = 90) -> Optional[Dict[str, Any]]:
    """Net open-market buying by promoters, directors and KMP over `days`, plus pledges."""
    rows = trades(symbol, days)
    if not rows:
        return None
    core = [r for r in rows if category_of(r.get("category", ""))[0] >= 0.8 and "market" in (r.get("mode") or "").lower()
            and "off" not in (r.get("mode") or "").lower()]
    buy = sum(r.get("value") or 0 for r in core if r["score"] > 0)
    sell = sum(r.get("value") or 0 for r in core if r["score"] < 0)
    pledges = sum(1 for r in rows if "pledge" in (r.get("reason") or "") or "invoked" in (r.get("reason") or ""))
    buyers = len({r.get("person") for r in core if r["score"] > 0})
    sellers = len({r.get("person") for r in core if r["score"] < 0})
    if buy > sell * 1.5 and buy > 0:
        label = "buying"
    elif sell > buy * 1.5 and sell > 0:
        label = "selling"
    else:
        label = "mixed" if (buy or sell) else "none"
    return {"days": days, "filings": len({r["link"] for r in rows}), "transactions": len(rows),
            "insider_buy_value": buy, "insider_sell_value": sell, "net_value": buy - sell,
            "buyers": buyers, "sellers": sellers, "pledge_events": pledges, "label": label,
            "recent": [{k: r.get(k) for k in ("date", "who", "person", "txn", "mode", "qty", "value", "score",
                                              "reason", "link")} for r in rows[:8]]}


def _crore(v: Optional[float]) -> str:
    if not v:
        return ""
    return f" (Rs {v / 1e7:,.2f} cr)" if v >= 1e6 else f" (Rs {v:,.0f})"


def as_news(symbol: str, days: int = 14) -> List[Dict[str, Any]]:
    """Recent scored insider trades as news items: one per filing, with the summed score."""
    by_link: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in trades(symbol, days):
        by_link[r["link"]].append(r)
    out = []
    for link, rs in by_link.items():
        s = max(-1.0, min(1.0, sum(r["score"] for r in rs)))
        r0 = max(rs, key=lambda r: abs(r["score"]))
        qty = sum(r.get("qty") or 0 for r in rs)
        val = sum(r.get("value") or 0 for r in rs)
        verb = (r0.get("txn") or "traded").lower()
        title = (f"Insider trade: {r0['who']} {r0.get('person') or ''} - {verb} {qty:,.0f} shares"
                 f"{_crore(val)} via {r0.get('mode') or 'unknown mode'}"
                 + (f" ({len(rs)} transactions)" if len(rs) > 1 else ""))
        out.append({"title": re.sub(r"\s+", " ", title), "publisher": "NSE insider filing", "link": link,
                    "providerPublishTime": r0.get("ts"), "kind": "insider", "sentiment": s,
                    "reason": r0["reason"], "material": s != 0})
    out.sort(key=lambda x: -(x.get("providerPublishTime") or 0))
    return out
