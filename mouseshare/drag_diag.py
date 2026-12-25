"""Append-only diagnostics for cross-screen drag/drop.

A drag spans two computers and several protocol frames; when it fails the status
line alone cannot say which hop broke. Every stage writes one line to
``drag-diagnostics.txt`` in the config directory so a failed attempt can be
sent back verbatim.
"""
import json
import time
from datetime import datetime

from .config import data_dir

MAX_LINES = 600


def log(stage, **fields):
    try:
        path = data_dir() / 'drag-diagnostics.txt'
        try:
            lines = path.read_text(encoding='utf-8').splitlines()
        except OSError:
            lines = []
        clean = {}
        for key, value in fields.items():
            if isinstance(value, (str, int, float, bool)) or value is None:
                clean[key] = value
            else:
                clean[key] = repr(value)
        lines.append(f"{datetime.now().isoformat(timespec='milliseconds')} "
                     f"{stage} {json.dumps(clean, ensure_ascii=False, default=str)}")
        path.write_text('\n'.join(lines[-MAX_LINES:]) + '\n', encoding='utf-8')
    except Exception:  # noqa: BLE001 - diagnostics must never break a drag
        pass


def stamp():
    return round(time.monotonic() * 1000)
