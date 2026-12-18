"""Your own data, kept in <project>/userdata/ (git-ignored): watchlist, manual
holdings, prediction journal, alerts, scan results, the NSE announcement archive
and the news-score log. Small JSON / JSON-lines files, written atomically."""
import json
import os
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List

from . import config

_lock = threading.RLock()


def path(name: str) -> Path:
    d = Path(config.USERDATA_DIR)
    p = d / name
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _write_text(p: Path, text: str) -> None:
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, p)


def read_json(name: str, default: Any) -> Any:
    with _lock:
        try:
            return json.loads(path(name).read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return default


def write_json(name: str, data: Any) -> None:
    with _lock:
        _write_text(path(name), json.dumps(data, indent=1, ensure_ascii=False, default=str))


def read_jsonl(name: str) -> List[Dict[str, Any]]:
    with _lock:
        try:
            lines = path(name).read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return []
    out = []
    for line in lines:
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue   # a torn line must not lose the rest
    return out


def append_jsonl(name: str, rows: Iterable[Dict[str, Any]]) -> None:
    rows = list(rows)
    if not rows:
        return
    with _lock:
        with open(path(name), "a", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")


def write_jsonl(name: str, rows: Iterable[Dict[str, Any]]) -> None:
    with _lock:
        _write_text(path(name), "".join(json.dumps(r, ensure_ascii=False, default=str) + "\n" for r in rows))


def locked():
    """Context manager for read-modify-write sequences across files."""
    return _lock
