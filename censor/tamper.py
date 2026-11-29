"""Tamper log: logs\\tamper.log - everything that changed how (or whether) the censor works, with
times, so it's clear afterwards what happened: settings changed in the tray or through the API,
pausing, quitting, restarting, being ended without Quit (and how long it was off), config.toml
edits the file guard put back, and the watchdog / keeper starting it again.

Plain text, one event per line; kept under ~1 MB (the older half moves to tamper.log.1).
"""
from __future__ import annotations

import time
from pathlib import Path

LOG_FILE = Path(__file__).resolve().parent.parent / "logs" / "tamper.log"


def log(msg: str) -> None:
    print(f"[tamper] {msg}")
    try:
        LOG_FILE.parent.mkdir(exist_ok=True)
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > 1_000_000:
            LOG_FILE.replace(LOG_FILE.with_suffix(".log.1"))
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}\n")
    except OSError:
        pass


def when(t: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))


def span(seconds: float) -> str:
    s = int(seconds)
    if s < 90:
        return f"{s} s"
    if s < 5400:
        return f"{s // 60} min"
    return f"{s / 3600:.1f} h"
