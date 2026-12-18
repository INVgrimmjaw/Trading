"""Runtime settings. Every value can be overridden with an environment variable,
or with a line in the project's `.env` file (see `.env.example`)."""
import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CACHE_DIR = PROJECT_ROOT / "backend" / ".cache"


def _load_env_file(path: Path) -> None:
    """Read KEY=VALUE lines into os.environ. Real environment variables win."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


_load_env_file(PROJECT_ROOT / ".env")

# Trading horizons. `days` is the forward window every backtest, hit rate and ML
# label is measured over; `atr_mult` scales stop-loss distance to that horizon.
HORIZONS = {
    "short": {"days": 5, "label": "Short-term (about 1 week)", "atr_mult": 1.5},
    "swing": {"days": 10, "label": "Swing (about 2 weeks)", "atr_mult": 2.0},
    "position": {"days": 30, "label": "Positional (about 6 weeks)", "atr_mult": 3.0},
}
DEFAULT_HORIZON = os.getenv("DEFAULT_HORIZON", "position")   # the horizon with a measured edge

# How much daily history to download. More history = more backtest samples.
HISTORY_PERIOD = os.getenv("HISTORY_PERIOD", "5y")
MIN_BARS = 260  # need at least ~1 year for SMA200 and pattern detection

CACHE_TTL_SECONDS = int(os.getenv("CACHE_TTL_SECONDS", "900"))

# Price source. "auto": Angel One SmartAPI for NSE/BSE symbols and Indian indices
# when the four ANGEL_* values are set, Yahoo Finance for everything else and as
# the fallback. "yahoo": always Yahoo Finance.
MARKET_DATA_PROVIDER = os.getenv("MARKET_DATA_PROVIDER", "auto").strip().lower()
ANGEL_API_KEY = os.getenv("ANGEL_API_KEY", "").strip()
ANGEL_CLIENT_CODE = os.getenv("ANGEL_CLIENT_CODE", "").strip()
ANGEL_MPIN = os.getenv("ANGEL_MPIN", "").strip()
ANGEL_TOTP_SECRET = os.getenv("ANGEL_TOTP_SECRET", "").strip()
# Warn when the primary source's last close differs from Yahoo's by more than this.
CROSS_CHECK_TOLERANCE = float(os.getenv("CROSS_CHECK_TOLERANCE", "0.01"))

# Your own data (watchlist, holdings, journal, alerts, scan results). Git-ignored.
USERDATA_DIR = Path(os.getenv("USERDATA_DIR", str(PROJECT_ROOT / "userdata")))

# Scanner and the daily after-close job (python -m app.daily, scheduled by schedule_daily.ps1).
SCAN_WORKERS = int(os.getenv("SCAN_WORKERS", "3"))
# 30 days is the horizon with a measured out-of-sample edge, so the daily job uses it.
DAILY_HORIZON = os.getenv("DAILY_HORIZON", "position")
DAILY_SCAN_LISTS = [s.strip() for s in os.getenv("DAILY_SCAN_LISTS", "watchlist,holdings,nifty50").split(",")
                    if s.strip()]

# Alerts: Windows notifications (on by default) and, optionally, Telegram.
DESKTOP_NOTIFICATIONS = os.getenv("DESKTOP_NOTIFICATIONS", "1").strip() not in ("0", "false", "no", "off")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

# NSE delivery data (daily MTO files) used by the delivery % signal.
DELIVERY_SIGNAL = os.getenv("DELIVERY_SIGNAL", "1").strip() not in ("0", "false", "no", "off")
HTTP_USER_AGENT = "SignalDesk/1.0 (personal research tool)"

# Verdict thresholds on the final score (-100..100).
BUY_THRESHOLD = float(os.getenv("BUY_THRESHOLD", "20"))
STRONG_THRESHOLD = float(os.getenv("STRONG_THRESHOLD", "45"))

# Blend weights for the final score. ML weight is further scaled by the model's
# measured out-of-sample skill; news weight applies only when news is available.
TECH_WEIGHT = float(os.getenv("TECH_WEIGHT", "0.60"))
ML_WEIGHT = float(os.getenv("ML_WEIGHT", "0.25"))
NEWS_WEIGHT = float(os.getenv("NEWS_WEIGHT", "0.15"))

# News provider: "llm" (NSE filings, insider trades and Yahoo headlines read by an LLM;
# keyword scoring until an API key is set), "official" (the same items, keyword scored),
# "headlines" (Yahoo headlines only) or "none".
NEWS_PROVIDER = os.getenv("NEWS_PROVIDER", "llm")

# LLM news reader: "groq" (GROQ_API_KEY, free at console.groq.com/keys) or "claude"
# (ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN or an `ant auth login` profile).
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "groq").strip().lower()
# Empty = the provider's default: openai/gpt-oss-120b on Groq, claude-opus-5-5 on Claude.
LLM_MODEL = os.getenv("LLM_MODEL", "").strip()
LLM_EFFORT = os.getenv("LLM_EFFORT", "low").strip()        # reasoning effort: low | medium | high
LLM_MAX_ITEMS = int(os.getenv("LLM_MAX_ITEMS", "25"))      # newest items sent per stock

# Fundamentals check (Yahoo Finance): warns on BUY verdicts for weak companies.
FUNDAMENTALS = os.getenv("FUNDAMENTALS", "1").strip() not in ("0", "false", "no", "off")

# Momentum ranking (Rank tab): top N by the tested momentum measure.
RANK_LIST = os.getenv("RANK_LIST", "nifty200")
RANK_TOP_N = int(os.getenv("RANK_TOP_N", "20"))

# Paper trading: two simulated accounts that follow the signals and the ranking.
PAPER_CAPITAL = float(os.getenv("PAPER_CAPITAL", "1000000"))
PAPER_RISK_PCT = float(os.getenv("PAPER_RISK_PCT", "1.0"))        # % of equity risked per signal trade
PAPER_MAX_POSITIONS = int(os.getenv("PAPER_MAX_POSITIONS", "10"))
PAPER_SIGNAL_LIST = os.getenv("PAPER_SIGNAL_LIST", "nifty50")
PAPER_MIN_ACTION = os.getenv("PAPER_MIN_ACTION", "STRONG BUY")      # or "BUY"

# Telegram commands (/analyze TCS ...). Needs TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID;
# only messages from that chat are answered.
TELEGRAM_COMMANDS = os.getenv("TELEGRAM_COMMANDS", "1").strip() not in ("0", "false", "no", "off")

# Stop-loss orders on Angel One (GTT rules). Off unless you turn it on; every
# order is shown for confirmation first and only SELL stops up to your holding are allowed.
ANGEL_ORDERS = os.getenv("ANGEL_ORDERS", "0").strip() in ("1", "true", "yes", "on")

# Round-trip cost assumption used in the strategy backtest (0.1% per side).
COST_PER_SIDE = float(os.getenv("COST_PER_SIDE", "0.001"))

CHART_BARS = 400  # bars sent to the frontend chart
