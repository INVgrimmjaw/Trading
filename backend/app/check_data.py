"""Check where prices come from and whether Angel One login works.

    python -m app.check_data                 # RELIANCE.NS and NIFTY 50
    python -m app.check_data TCS.NS ^NSEI
"""
import sys

from . import config
from .data import angel_one, market_data


def _show(symbol: str) -> bool:
    print(f"\n== {symbol}")
    try:
        df, meta = market_data.get_history(symbol)
    except Exception as e:
        print(f"   FAILED: {type(e).__name__}: {e}")
        return False
    ds = meta.get("data_source", {})
    print(f"   source      {ds.get('label')}" + (f"  [{ds.get('symbol')}, token {ds.get('token')}]"
                                                  if ds.get("provider") == "angel" else ""))
    if ds.get("fallback_reason"):
        print(f"   fallback    {ds['fallback_reason']}")
    print(f"   bars        {len(df)}  ({df.index[0].date()} to {df.index[-1].date()})")
    print(f"   adjusted    {ds.get('adjusted')}")
    for s in ds.get("splits") or []:
        print(f"   split       {s['date']}  x{s['ratio']:g}  "
              + ("applied" if s["applied"] else "already in the data"))
    cc = ds.get("cross_check")
    if cc:
        print(f"   cross-check {cc['date']}: {cc['primary']:.2f} vs Yahoo {cc['other']:.2f} "
              f"({cc['diff_pct'] * 100:+.2f}%)  {'OK' if cc['ok'] else 'MISMATCH'}")
    for w in ds.get("warnings") or []:
        print(f"   warning     {w}")
    print("   " + df.tail(3).round(2).to_string().replace("\n", "\n   "))
    return ds.get("provider") == "angel" or not angel_one.available()


def main() -> int:
    symbols = sys.argv[1:] or ["RELIANCE.NS", "^NSEI"]
    st = market_data.provider_status()
    print(f"Provider mode: {st['mode']}.  Indian stocks: {st['india']}.  Others: {st['other']}.")
    if not angel_one.available():
        missing = [k for k in ("ANGEL_API_KEY", "ANGEL_CLIENT_CODE", "ANGEL_MPIN", "ANGEL_TOTP_SECRET")
                   if not getattr(config, k)]
        if config.MARKET_DATA_PROVIDER == "yahoo":
            print("Angel One is switched off (MARKET_DATA_PROVIDER=yahoo).")
        else:
            print(f"Angel One is not configured. Missing in {config.PROJECT_ROOT / '.env'}: {', '.join(missing)}")
    ok = all([_show(s) for s in symbols])
    err = angel_one.status().get("last_error")
    if err:
        print(f"\nAngel One login error: {err}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
