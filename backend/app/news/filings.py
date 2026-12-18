"""Official company announcements from NSE's public RSS feed.

Source: https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml
(about the last 13 hours of filings). Every fetch is merged into a local archive
(userdata/nse_announcements.jsonl, deduplicated by link, kept FILINGS_KEEP_DAYS),
so history builds up while the server or the daily job runs. Routine compliance
filings (trading window, newspaper copies, certificates...) are dropped.

Each filing is scored from its SUBJECT category with a small rule table (orders,
buybacks, dividends are positive; insolvency, auditor resignation, defaults are
negative); press releases and general updates fall back to the headline lexicon
on their description.
"""
import re
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from xml.etree import ElementTree

import requests

from .. import config, userdata
from .headlines import clean_company, score_headline

RSS_URL = "https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml"
ARCHIVE = "nse_announcements.jsonl"
FILINGS_KEEP_DAYS = 60
FETCH_TTL = 15 * 60
_lock = threading.Lock()
_state: Dict[str, Any] = {"fetched": 0.0, "items": None, "mtime": None}

# Routine filings that say nothing about the business.
IGNORE = re.compile(
    r"trading window|newspaper|copy of|certificate under|reg(ulation)?\.? ?74|74 ?\(5\)|compliance certificate|"
    r"loss of share|duplicate share|change in (registered|address)|esop|esos|employee stock|record date|"
    r"book closure|shareholders meeting|agm|postal ballot|e-voting|scrutinizer|investor complaints|"
    r"statement of deviation|related party|secretarial|closure of trading|intimation of loss|"
    r"updates? on (sub|wholly)|reg\. ?(39|40)|transfer of shares|demat|kyc|unclaimed|iepf|"
    r"analysts?/?institutional investor meet|investor meet|con\. ?call|earnings call|audio recording|transcript|"
    r"confirmation of redemption|payment of interest",
    re.IGNORECASE)

# (pattern on SUBJECT + description, score, reason). First match wins. A score of
# None marks an ambiguous category: its description is scored with the lexicon.
RULES: List[Tuple[re.Pattern, Optional[float], str]] = [(re.compile(p, re.IGNORECASE), s, r) for p, s, r in [
    (r"granting/withdrawal/surrender", None, ""),
    (r"termination of orders|cancell?ation of (an )?(order|contract)", -0.3, "order amended or cancelled"),
    (r"disruption of operations", -0.4, "operations disrupted"),
    (r"insolvency|liquidation|winding up|nclt admits", -1.0, "insolvency / liquidation"),
    (r"resignation of (the )?(statutory )?auditor", -0.9, "auditor resigned"),
    (r"default|delay in (payment|interest|repayment)|non-payment", -0.8, "payment default or delay"),
    (r"fraud|forensic|search and seizure|search operation|survey by income tax|raid", -0.8,
     "fraud / investigation"),
    (r"credit rating.*(downgrade|revised (to|downward))|downgrade", -0.6, "credit rating downgrade"),
    (r"pledge|encumbrance.*(creation|created)", -0.3, "promoter pledge"),
    (r"penalty|show cause|sebi order|adjudication", -0.4, "regulatory penalty"),
    (r"resignation of (md|ceo|managing director|chief executive|cfo|chief financial)", -0.4,
     "top executive resigned"),
    (r"litigation|dispute|arbitration award against", -0.3, "litigation"),
    (r"buy ?back", 0.7, "buyback"),
    (r"bonus", 0.5, "bonus issue"),
    (r"(bagging|receiving|award|awarding|receipt) of (an )?orders?|bagging/receiving of orders|awarding of order|"
     r"order (win|received|bagged)|letter of (award|intent)|bags? (an? )?(new )?orders?|wins? (an? )?orders?",
     0.5, "order / contract win"),
    (r"credit rating.*(upgrade|revised upward)|upgrade", 0.5, "credit rating upgrade"),
    (r"(interim|final|special) dividend|dividend", 0.3, "dividend"),
    (r"acquisition|amalgamation|merger|scheme of arrangement", 0.2, "acquisition / restructuring"),
    (r"(capacity|plant) (expansion|commission)|commencement of commercial|commissioning", 0.4,
     "capacity expansion"),
    (r"approval|approved by (usfda|fda|dcgi)|establishment inspection report|eir", 0.4, "regulatory approval"),
    (r"warning letter|form 483|observations", -0.5, "regulator observations"),
]]


def norm_name(name: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", clean_company(name or "").upper())


_SYM_FROM_LINK = re.compile(r"/corporate/([A-Z0-9&\-]+?)_\d{8}")


def _parse_date(s: str) -> Optional[float]:
    try:
        return datetime.strptime(s.strip(), "%d-%b-%Y %H:%M:%S").timestamp()
    except ValueError:
        return None


def parse_rss(xml_text: str) -> List[Dict[str, Any]]:
    out = []
    root = ElementTree.fromstring(xml_text)
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        desc = (it.findtext("description") or "").strip()
        body, _, subject = desc.partition("|SUBJECT:")
        subject = subject.strip()
        if not link or IGNORE.search(subject) or IGNORE.search(body[:160]):
            continue
        m = _SYM_FROM_LINK.search(link)
        out.append({"company": title, "co": norm_name(title), "sym": m.group(1) if m else None,
                    "subject": subject, "text": re.sub(r"\s+", " ", body)[:400], "link": link,
                    "ts": _parse_date(it.findtext("pubDate") or "")})
    return out


def refresh(force: bool = False) -> int:
    """Fetch the RSS feed (at most every 15 minutes) and merge it into the archive. Returns new items."""
    with _lock:
        if not force and time.time() - _state["fetched"] < FETCH_TTL:
            return 0
        _state["fetched"] = time.time()
    r = requests.get(RSS_URL, headers={"User-Agent": config.HTTP_USER_AGENT}, timeout=20)
    r.raise_for_status()
    fresh = parse_rss(r.content.decode("utf-8", "replace"))
    cutoff = time.time() - FILINGS_KEEP_DAYS * 86400
    with userdata.locked():
        old = userdata.read_jsonl(ARCHIVE)
        seen = {x["link"] for x in old}
        new = [x for x in fresh if x["link"] not in seen]
        kept = [x for x in old if (x.get("ts") or 0) >= cutoff]
        if new or len(kept) != len(old):
            userdata.write_jsonl(ARCHIVE, kept + new)
    return len(new)


def _archive() -> List[Dict[str, Any]]:
    p = userdata.path(ARCHIVE)
    mtime = p.stat().st_mtime if p.is_file() else None
    if _state["items"] is None or _state["mtime"] != mtime:
        _state["items"] = userdata.read_jsonl(ARCHIVE)
        _state["mtime"] = mtime
    return _state["items"]


def score_filing(subject: str, text: str) -> Tuple[float, str, bool]:
    """(score -1..1, reason, material). Unmatched categories use the headline lexicon at half strength."""
    blob = f"{subject} {text}"
    for pat, s, reason in RULES:
        if pat.search(blob):
            if s is None:
                break
            return s, reason, True
    s, why = score_headline(text)
    return s * 0.5, (f"keywords: {why}" if why else ""), False


def for_stock(symbol: str, company: str, days: int = 14) -> List[Dict[str, Any]]:
    """Archived filings for one NSE/BSE-listed stock from the last `days` days, newest first."""
    if not symbol.upper().endswith((".NS", ".BO")):
        return []
    try:
        refresh()
    except Exception:
        pass  # offline: archive only
    base = symbol.upper().rsplit(".", 1)[0]
    co = norm_name(company)
    cutoff = time.time() - days * 86400
    hits = [x for x in _archive() if (x.get("ts") or 0) >= cutoff and
            (x.get("sym") == base or (co and x.get("co") == co))]
    hits.sort(key=lambda x: -(x.get("ts") or 0))
    out = []
    for x in hits:
        s, why, material = score_filing(x.get("subject", ""), x.get("text", ""))
        out.append({**x, "sentiment": s, "reason": why, "material": material})
    return out


def as_headlines(filings: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Filings in the Yahoo-headline shape the LLM provider receives."""
    return [{"title": f"{x['subject']}: {x['text']}" if x.get("subject") else x["text"],
             "publisher": "NSE filing", "link": x["link"], "providerPublishTime": x.get("ts"),
             "kind": "filing"} for x in filings]

