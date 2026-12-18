"""Command-line analysis.

    python -m app.cli "Reliance Industries"
    python -m app.cli TCS.NS --horizon position --no-news
"""
import argparse
import sys

from . import config, engine, journal


def main() -> int:
    ap = argparse.ArgumentParser(description="Buy / sell / hold analysis for one stock")
    ap.add_argument("query", help="company name or ticker, e.g. 'Infosys' or INFY.NS")
    ap.add_argument("--horizon", choices=list(config.HORIZONS), default=config.DEFAULT_HORIZON)
    ap.add_argument("--no-news", action="store_true")
    a = ap.parse_args()

    r = engine.analyze(a.query, a.horizon, not a.no_news)
    try:
        journal.record(r, "analyze")
    except OSError:
        pass
    v, p, cur = r["verdict"], r["plan"], r["currency"]
    side = p["short"] if p["bias"] == "short" else p["long"]
    print(f"\n{r['name']} ({r['symbol']}, {r['exchange']})  as of {r['as_of']}")
    print(f"Price {r['price']['last']:.2f} {cur}   ({r['price']['change_pct'] * 100:+.2f}%)")
    print(f"\nVERDICT: {v['action']}   score {v['score']:+.0f}/100   confidence {v['confidence_label']}")
    print(v["summary"])
    for x in v["reasons_for"]:
        print(f"  + {x['text']}")
    for x in v["reasons_against"]:
        print(f"  - {x['text']}")
    print(f"\nPlan ({side['direction']}, {r['horizon']['label']}):")
    print(f"  Entry zone  {side['entry_zone'][0]:.2f} - {side['entry_zone'][1]:.2f}")
    print(f"  Stop-loss   {side['stop_loss']:.2f}  ({side['stop_basis']})")
    for i, t in enumerate(side["targets"], 1):
        print(f"  Target {i}    {t['price']:.2f}  ({t['rr']:.1f}R, {t['basis']})")
    for note in side["notes"]:
        print(f"  Note: {note}")
    print(f"  Buy trigger:  {p['triggers']['buy']['text']}")
    print(f"  Sell trigger: {p['triggers']['sell']['text']}")
    print(f"  If you hold:  {p['holding_advice']}")
    if r.get("news") and r["news"]["available"]:
        print(f"\nNews: {r['news']['label']} ({r['news']['score']:+.2f}) - {r['news']['summary']}")
    print(f"\n{r['disclaimer']}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
