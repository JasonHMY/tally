"""Ingestor registry, incremental refresh and orchestrator."""

import threading
import time
import traceback
from pathlib import Path

from ..config import HUB
from ..db import keep_rows, open_db
from . import (
    amp,
    antigravity,
    claude,
    cline_family,
    codex,
    copilot,
    cursor_cache,
    devin,
    droid,
    dsbot,
    gemini_cli,
    grok,
    kimi,
    openclaw,
    opencode,
    pi,
    sqlite_agents,
    vibe,
)

REFRESH_SECONDS = 20
INGEST_LOCK = threading.Lock()
_LAST_INGEST = {}
ALLOW_INGEST = True

INGESTORS = (
    ("dsbot", dsbot.ingest),
    ("codex", codex.ingest),
    ("antigravity", antigravity.ingest),
    ("claude", claude.ingest),
    ("grok", grok.ingest),
    ("devin", devin.ingest),
    ("pi", pi.ingest),
    ("omp", pi.ingest_omp),
    ("opencode", opencode.ingest),
    ("kimi", kimi.ingest),
    ("amp", amp.ingest),
    ("droid", droid.ingest),
    ("openclaw", openclaw.ingest),
    ("copilot", copilot.ingest),
    ("gemini_cli", gemini_cli.ingest),
    ("cline_family", cline_family.ingest),
    ("vibe", vibe.ingest),
    ("goose", sqlite_agents.ingest_goose),
    ("hermes", sqlite_agents.ingest_hermes),
    ("cursor_cache", cursor_cache.ingest),
)

DAILY_SOURCES = HUB["daily"]

SOURCE_INFO = (
    dsbot.SOURCE_META
    + devin.SOURCE_META
    + antigravity.SOURCE_META
    + claude.SOURCE_META
    + codex.SOURCE_META
    + grok.SOURCE_META
    + pi.SOURCE_META
    + opencode.SOURCE_META
    + kimi.SOURCE_META
    + amp.SOURCE_META
    + droid.SOURCE_META
    + openclaw.SOURCE_META
    + copilot.SOURCE_META
    + gemini_cli.SOURCE_META
    + cline_family.SOURCE_META
    + vibe.SOURCE_META
    + sqlite_agents.SOURCE_META
    + cursor_cache.SOURCE_META
    + [{"id": key, "label": label} for key, label in DAILY_SOURCES.items()]
)


def set_allow_ingest(enabled):
    global ALLOW_INGEST
    ALLOW_INGEST = bool(enabled)


def ensure_fresh(force=False, db_path=None):
    failed = []
    if not ALLOW_INGEST and db_path is None:
        return failed
    key = "__default__" if db_path is None else str(Path(db_path).resolve())
    now = time.time()
    if not force and now - _LAST_INGEST.get(key, 0.0) < REFRESH_SECONDS:
        return failed
    with INGEST_LOCK:
        now = time.time()
        if not force and now - _LAST_INGEST.get(key, 0.0) < REFRESH_SECONDS:
            return failed
        conn = open_db(db_path=db_path)
        try:
            keep_rows(conn)
            for name, fn in INGESTORS:
                try:
                    result = fn(conn)
                    if isinstance(result, dict) and result.get("error"):
                        failed.append(name)
                        conn.rollback()
                        continue
                    conn.commit()
                except Exception:
                    failed.append(name)
                    conn.rollback()
                    print("Tally: %s ingest failed" % name, flush=True)
                    traceback.print_exc()
        finally:
            conn.close()
        _LAST_INGEST[key] = time.time()
    return failed
