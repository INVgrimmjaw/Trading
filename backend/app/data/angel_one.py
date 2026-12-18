"""Angel One SmartAPI: daily candles for NSE / BSE stocks and Indian indices.

Setup (all four values go in the project's .env file, see .env.example):
    ANGEL_API_KEY      API key of an app created at smartapi.angelone.in
    ANGEL_CLIENT_CODE  your Angel One client ID
    ANGEL_MPIN         your 4-digit MPIN (SmartAPI no longer accepts the password)
    ANGEL_TOTP_SECRET  the secret shown when enabling TOTP at smartapi.angelone.in/enable-totp

Notes from the API's behaviour:
  * Candles are raw exchange prices. Splits and bonus issues are not
    back-adjusted; market_data applies split factors after fetching.
  * One request is reported to return at most ~500 candles, so history is
    fetched in 700-calendar-day chunks (~480 trading days).
  * getCandleData allows about 3 requests a second; spurious rate-limit errors
    happen, so those are retried with back-off.
  * Error replies come as {"status"| "success": false, "errorcode"|"errorCode": ...}.
Credentials are only sent to Angel One and are never logged.
"""
import base64
import hashlib
import hmac
import json
import re
import struct
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import requests

from .. import config

ROOT = "https://apiconnect.angelone.in"
LOGIN_PATH = "/rest/auth/angelbroking/user/v1/loginByPassword"
CANDLE_PATH = "/rest/secure/angelbroking/historical/v1/getCandleData"
HOLDINGS_PATH = "/rest/secure/angelbroking/portfolio/v1/getHolding"
SCRIP_MASTER_URL = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"

CHUNK_DAYS = 700
MIN_REQUEST_GAP = 0.4          # seconds between candle requests (limit: 3 per second)
RETRIES = 3
LOGIN_COOLDOWN = 600           # after a failed login, use Yahoo for 10 minutes instead of retrying
SESSION_MAX_AGE = 6 * 3600     # log in again after 6 hours even without an error
INSTRUMENT_MAX_AGE = 24 * 3600
TOKEN_ERRORS = {"AG8001", "AG8002", "AG8003"}   # invalid / expired / missing token
RATE_ERRORS = {"AB1021", "AB1019"}

IST = timezone(timedelta(hours=5, minutes=30))
INSTRUMENT_FILE = config.CACHE_DIR / "angel_instruments.json"

# Yahoo index symbol -> (exchange, Angel trading symbol)
INDEX_MAP = {
    "^NSEI": ("NSE", "NIFTY 50"),
    "^NSEBANK": ("NSE", "NIFTY BANK"),
    "^CNXIT": ("NSE", "NIFTY IT"),
    "^CRSLDX": ("NSE", "NIFTY 500"),
    "^BSESN": ("BSE", "SENSEX"),
}
NSE_SERIES = ("EQ", "BE", "BZ", "SM", "ST")


class AngelError(Exception):
    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# TOTP (RFC 6238), so login needs no extra package.
# ---------------------------------------------------------------------------
def totp(secret: str, for_time: Optional[float] = None, digits: int = 6, step: int = 30) -> str:
    s = re.sub(r"\s+", "", secret).upper()
    key = base64.b32decode(s + "=" * (-len(s) % 8))
    counter = int((time.time() if for_time is None else for_time) // step)
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    code = (struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code).zfill(digits)


# ---------------------------------------------------------------------------
# Session and HTTP
# ---------------------------------------------------------------------------
class _State:
    def __init__(self) -> None:
        self.jwt: Optional[str] = None
        self.logged_in_at = 0.0
        self.login_error: Optional[str] = None
        self.login_blocked_until = 0.0
        self.last_request = 0.0
        self.lock = threading.RLock()
        self.instruments: Optional[Dict[str, Any]] = None
        self.instruments_loaded_at = 0.0
        self.instrument_lock = threading.Lock()


_state = _State()


def available() -> bool:
    """True when all four credentials are set and the provider is not switched off."""
    return config.MARKET_DATA_PROVIDER != "yahoo" and all(
        (config.ANGEL_API_KEY, config.ANGEL_CLIENT_CODE, config.ANGEL_MPIN, config.ANGEL_TOTP_SECRET))


def status() -> Dict[str, Any]:
    return {
        "configured": available(),
        "logged_in": bool(_state.jwt),
        "last_error": _state.login_error,
        "instruments": bool(_state.instruments),
    }


def _headers(auth: bool) -> Dict[str, str]:
    # Same fixed client headers the official smartapi-python SDK sends.
    h = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-UserType": "USER",
        "X-SourceID": "WEB",
        "X-ClientLocalIP": "127.0.0.1",
        "X-ClientPublicIP": "106.193.147.98",
        "X-MACAddress": ":".join(re.findall("..", "%012x" % uuid.getnode())),
        "X-PrivateKey": config.ANGEL_API_KEY,
    }
    if auth and _state.jwt:
        h["Authorization"] = f"Bearer {_state.jwt}"
    return h


def _post(path: str, body: Optional[Dict[str, Any]], auth: bool = True, method: str = "POST") -> Dict[str, Any]:
    if method == "GET":
        r = requests.get(ROOT + path, headers=_headers(auth), timeout=20)
    else:
        r = requests.post(ROOT + path, data=json.dumps(body), headers=_headers(auth), timeout=20)
    try:
        data = r.json()
    except ValueError:
        text = (r.text or "").strip()[:160]
        code = "AB1021" if r.status_code in (403, 429) and "rate" in text.lower() else f"HTTP{r.status_code}"
        raise AngelError(f"HTTP {r.status_code}: {text or 'empty reply'}", code)
    ok = data.get("status", data.get("success"))
    if not ok:
        code = str(data.get("errorcode") or data.get("errorCode") or "")
        raise AngelError(str(data.get("message") or "request failed"), code)
    return data


def _login() -> None:
    now = time.time()
    if now < _state.login_blocked_until:
        raise AngelError(f"Angel One login failed recently ({_state.login_error}); retrying after a cool-down.",
                         "LOGIN")
    # A code about to expire may be stale by the time it arrives.
    if 30 - (now % 30) < 2:
        time.sleep(2.2)
    body = {"clientcode": config.ANGEL_CLIENT_CODE, "password": config.ANGEL_MPIN,
            "totp": totp(config.ANGEL_TOTP_SECRET)}
    try:
        data = _post(LOGIN_PATH, body, auth=False)
        jwt = (data.get("data") or {}).get("jwtToken")
        if not jwt:
            raise AngelError("login reply had no token", "LOGIN")
    except (AngelError, requests.RequestException, ValueError) as e:
        code = getattr(e, "code", "")
        _state.jwt = None
        _state.login_error = f"{e}" + (f" [{code}]" if code and code not in str(e) else "")
        _state.login_blocked_until = time.time() + LOGIN_COOLDOWN
        raise AngelError(f"Angel One login failed: {_state.login_error}", "LOGIN") from None
    _state.jwt = jwt[7:] if jwt.startswith("Bearer ") else jwt
    _state.logged_in_at = time.time()
    _state.login_error = None


def _ensure_session() -> None:
    if not available():
        raise AngelError("Angel One credentials are not set", "CONFIG")
    if not _state.jwt or time.time() - _state.logged_in_at > SESSION_MAX_AGE:
        _login()


def _call(path: str, body: Optional[Dict[str, Any]], method: str = "POST") -> Dict[str, Any]:
    """Authenticated request: serialised, throttled, re-login once, retry on rate limits."""
    with _state.lock:
        _ensure_session()
        relogged = False
        for attempt in range(RETRIES + 1):
            wait = MIN_REQUEST_GAP - (time.time() - _state.last_request)
            if wait > 0:
                time.sleep(wait)
            _state.last_request = time.time()
            try:
                return _post(path, body, method=method)
            except AngelError as e:
                if e.code in TOKEN_ERRORS and not relogged:
                    relogged = True
                    _state.jwt = None
                    _login()
                    continue
                rate = e.code in RATE_ERRORS or "rate" in str(e).lower() or "too many" in str(e).lower()
                if rate and attempt < RETRIES:
                    time.sleep(1.0 * 2 ** attempt)
                    continue
                raise
            except requests.RequestException as e:
                if attempt < 1:
                    time.sleep(1.0)
                    continue
                raise AngelError(f"network error: {type(e).__name__}", "NET") from None
        raise AngelError("request failed after retries", "RETRY")


# ---------------------------------------------------------------------------
# Instruments (symbol -> token). The public scrip master is ~40 MB, so a compact
# NSE/BSE extract is cached on disk and refreshed daily.
# ---------------------------------------------------------------------------
def _compact(rows: List[Dict[str, Any]]) -> List[List[str]]:
    out = []
    for r in rows:
        seg, typ = r.get("exch_seg"), r.get("instrumenttype", "")
        if seg in ("NSE", "BSE") and typ in ("", "AMXIDX"):
            out.append([seg, str(r.get("token", "")), str(r.get("symbol", "")), str(r.get("name", "")), typ])
    return out


def _index(rows: List[List[str]]) -> Dict[str, Any]:
    nse_symbol: Dict[str, str] = {}
    nse_name: Dict[str, Dict[str, str]] = {}
    bse_symbol: Dict[str, str] = {}
    bse_token: Dict[str, str] = {}
    indices: Dict[Tuple[str, str], str] = {}
    for seg, token, symbol, name, typ in rows:
        if typ == "AMXIDX":
            indices[(seg, symbol.upper())] = token
        elif seg == "NSE":
            nse_symbol[symbol.upper()] = token
            if "-" in symbol:
                base, series = symbol.rsplit("-", 1)
                nse_name.setdefault(base.upper(), {})[series.upper()] = token
        else:
            bse_symbol[symbol.upper()] = token
            bse_token[token] = symbol
    return {"nse_symbol": nse_symbol, "nse_name": nse_name, "bse_symbol": bse_symbol,
            "bse_token": bse_token, "indices": indices}


def _load_instruments() -> Dict[str, Any]:
    with _state.instrument_lock:
        if _state.instruments and time.time() - _state.instruments_loaded_at < INSTRUMENT_MAX_AGE:
            return _state.instruments
        rows: Optional[List[List[str]]] = None
        fresh = INSTRUMENT_FILE.is_file() and time.time() - INSTRUMENT_FILE.stat().st_mtime < INSTRUMENT_MAX_AGE
        if fresh:
            rows = json.loads(INSTRUMENT_FILE.read_text(encoding="utf-8"))
        else:
            try:
                r = requests.get(SCRIP_MASTER_URL, timeout=90)
                r.raise_for_status()
                rows = _compact(r.json())
                if len(rows) < 1000:
                    raise ValueError(f"only {len(rows)} NSE/BSE instruments in the scrip master")
                INSTRUMENT_FILE.parent.mkdir(parents=True, exist_ok=True)
                INSTRUMENT_FILE.write_text(json.dumps(rows, separators=(",", ":")), encoding="utf-8")
            except Exception as e:
                if INSTRUMENT_FILE.is_file():   # stale copy beats no copy
                    rows = json.loads(INSTRUMENT_FILE.read_text(encoding="utf-8"))
                else:
                    raise AngelError(f"could not download the instrument list: {type(e).__name__}", "INSTR") from None
        _state.instruments = _index(rows)
        _state.instruments_loaded_at = time.time()
        return _state.instruments


def supports(symbol: str) -> bool:
    s = symbol.upper()
    return s.endswith((".NS", ".BO")) or s in INDEX_MAP


def lookup(symbol: str, instruments: Optional[Dict[str, Any]] = None) -> Optional[Tuple[str, str, str]]:
    """Yahoo-style symbol (RELIANCE.NS, 500325.BO, ^NSEI) -> (exchange, token, Angel symbol)."""
    s = symbol.upper()
    if not supports(s):
        return None
    ins = instruments or _load_instruments()
    if s in INDEX_MAP:
        seg, name = INDEX_MAP[s]
        tok = ins["indices"].get((seg, name))
        return (seg, tok, name) if tok else None
    base = s[:-3]
    if s.endswith(".NS"):
        tok = ins["nse_symbol"].get(f"{base}-EQ")
        if tok:
            return "NSE", tok, f"{base}-EQ"
        series = ins["nse_name"].get(base, {})
        for sr in NSE_SERIES:
            if sr in series:
                return "NSE", series[sr], f"{base}-{sr}"
        tok = ins["nse_symbol"].get(base)
        return ("NSE", tok, base) if tok else None
    tok = ins["bse_symbol"].get(base)
    if tok:
        return "BSE", tok, base
    if base in ins["bse_token"]:
        return "BSE", base, ins["bse_token"][base]
    return None


# ---------------------------------------------------------------------------
# Candles
# ---------------------------------------------------------------------------
def today_ist() -> date:
    return datetime.now(IST).date()


def _candles(exchange: str, token: str, start: date, end: date) -> List[List[Any]]:
    body = {"exchange": exchange, "symboltoken": token, "interval": "ONE_DAY",
            "fromdate": f"{start:%Y-%m-%d} 09:00", "todate": f"{end:%Y-%m-%d} 15:30"}
    data = _call(CANDLE_PATH, body)
    return data.get("data") or []


def daily_history(exchange: str, token: str, start: date, end: Optional[date] = None) -> pd.DataFrame:
    """Raw (unadjusted) daily OHLCV from `start` to `end`, newest chunk first.
    Stops at the first empty chunk once data has been found (start of listing)."""
    end = end or today_ist()
    rows: List[List[Any]] = []
    cur_end = end
    while cur_end >= start:
        cur_start = max(start, cur_end - timedelta(days=CHUNK_DAYS - 1))
        chunk = _candles(exchange, token, cur_start, cur_end)
        if not chunk and rows:
            break
        rows.extend(chunk)
        cur_end = cur_start - timedelta(days=1)
    if not rows:
        raise AngelError(f"no daily candles for token {token} on {exchange}", "EMPTY")
    df = pd.DataFrame(rows, columns=["Date", "Open", "High", "Low", "Close", "Volume"])
    df.index = pd.DatetimeIndex(pd.to_datetime(df.pop("Date").astype(str).str[:10]))
    df = df.astype(float).sort_index()
    df = df[~df.index.duplicated(keep="last")]
    return df


def warm() -> None:
    """Load the instrument list and log in ahead of the first request (run at startup)."""
    try:
        _load_instruments()
        with _state.lock:
            _ensure_session()
    except Exception:
        pass   # status() reports the error; requests fall back to Yahoo


def holdings() -> List[Dict[str, Any]]:
    """Your long-term (demat) holdings, read-only. Each row is normalised to
    {symbol (Yahoo style, e.g. TCS.NS), name, qty, avg_price, ltp, exchange, isin}."""
    data = _call(HOLDINGS_PATH, None, method="GET").get("data") or []
    out = []
    for h in data:
        ts = str(h.get("tradingsymbol") or "")
        exch = str(h.get("exchange") or "NSE").upper()
        base = ts.rsplit("-", 1)[0] if ts.endswith(("-EQ", "-BE", "-BZ", "-SM", "-ST")) else ts
        if not base:
            continue
        qty = float(h.get("quantity") or 0) + float(h.get("t1quantity") or 0)
        if qty <= 0:
            continue
        out.append({"symbol": f"{base}.{'BO' if exch == 'BSE' else 'NS'}", "name": h.get("symbolname") or base,
                    "qty": qty, "avg_price": float(h.get("averageprice") or 0),
                    "ltp": float(h.get("ltp") or 0) or None, "exchange": exch, "isin": h.get("isin"),
                    "source": "Angel One"})
    return out
