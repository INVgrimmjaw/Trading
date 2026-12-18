"""Your watchlist (userdata/watchlist.json)."""
from datetime import date
from typing import Any, Dict, List

from . import userdata

FILE = "watchlist.json"


def items() -> List[Dict[str, Any]]:
    return userdata.read_json(FILE, {"items": []}).get("items", [])


def add(symbol: str, name: str = "") -> List[Dict[str, Any]]:
    symbol = symbol.strip().upper()
    with userdata.locked():
        cur = items()
        if not any(i["symbol"] == symbol for i in cur):
            cur.append({"symbol": symbol, "name": name or symbol, "added": date.today().isoformat()})
            userdata.write_json(FILE, {"items": cur})
        return cur


def remove(symbol: str) -> List[Dict[str, Any]]:
    symbol = symbol.strip().upper()
    with userdata.locked():
        cur = [i for i in items() if i["symbol"] != symbol]
        userdata.write_json(FILE, {"items": cur})
        return cur


def contains(symbol: str) -> bool:
    return any(i["symbol"] == symbol.upper() for i in items())
