"""DS Bot (DeepSeek Bot) ingestor: ~/.dsbot/data/bot/usage.sqlite (WAL-safe snapshot)."""

import os
import sqlite3
import tempfile
import traceback
from pathlib import Path

from ..config import HOME
from ..db import (
    COPY_PREFIX,
    copy_sqlite_safe,
    insert_events,
    make_event,
    meta_json,
    meta_set_json,
    readonly_sqlite,
    upsert_sessions,
)
from .utils import file_signature

DSBOT_CANDIDATES = (
    HOME / ".dsbot/data/bot/usage.sqlite",
    HOME / "Agent/dsbot/data/bot/usage.sqlite",
)

SOURCE_META = [
    {
        "id": "dsbot",
        "label": "DS Bot",
        "paths": list(DSBOT_CANDIDATES),
        "env": "TALLY_DSBOT_DB",
        "missing": "无本地数据库",
        "missing_en": "No local database found",
    }
]

_PROVIDER_MAP = {
    "deepseek-account": "deepseek",
    "deepseek-official": "deepseek",
    "cf": "deepseek",
    "kimicoding": "moonshot",
    "kimi-coding": "moonshot",
    "local-codex-cli": "openai",
}


def _resolve_db(db_path=None):
    if db_path:
        p = Path(db_path)
        return p if p.exists() else None
    env_db = os.environ.get("TALLY_DSBOT_DB")
    if env_db:
        p = Path(env_db).expanduser()
        return p if p.exists() else None
    for candidate in DSBOT_CANDIDATES:
        if candidate.exists():
            return candidate
    return None


def ingest(conn, db_path=None):
    """Ingest DS Bot calls & bot session names from usage.sqlite via WAL-safe snapshot."""
    target = _resolve_db(db_path)
    if not target:
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}

    try:
        sig = file_signature(target)
    except OSError:
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}

    if meta_json(conn, "dsbot_sig_v1") == sig:
        return {"files": 1, "events": 0, "sessions": 0, "excluded": 0}

    try:
        with tempfile.TemporaryDirectory(prefix=COPY_PREFIX % os.getpid()) as td:
            snap = Path(td) / "copy.db"
            copy_sqlite_safe(target, snap, timeout=5)
            src = readonly_sqlite(snap, timeout=5)
            try:
                tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "calls" not in tables:
                    return {"files": 1, "events": 0, "sessions": 0, "excluded": 0}
                owner_rows = []
                if "owners" in tables:
                    owner_rows = src.execute("SELECT session, owner, name FROM owners").fetchall()
                call_rows = src.execute(
                    "SELECT key, session, time, provider, model, kind, input, cache_read, cache_write, output "
                    "FROM calls"
                ).fetchall()
            finally:
                src.close()
    except (OSError, sqlite3.Error):
        traceback.print_exc()
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0, "error": True}

    session_rows = [
        ("dsbot", r["session"], r["name"] or "", "")
        for r in owner_rows
        if r["session"]
    ]

    events, void = [], []
    seen_sessions = set()
    for r in call_rows:
        inp = int(r["input"] or 0)
        cr = int(r["cache_read"] or 0)
        cw = int(r["cache_write"] or 0)
        out = int(r["output"] or 0)
        if not (inp or cr or cw or out):
            void.append(("dsbot:" + str(r["key"]),))  # still there and counts nothing: DS Bot took it back
            continue
        raw_prov = (r["provider"] or "").strip().lower()
        fallback_prov = _PROVIDER_MAP.get(raw_prov, raw_prov or "deepseek")
        sid = r["session"] or "unknown"
        kind = (r["kind"] or "turn").strip() or "turn"
        events.append(
            make_event(
                "dsbot:" + str(r["key"]),
                "dsbot",
                sid,
                "DS Bot",
                fallback_prov,
                r["model"] or "unknown",
                kind,
                int(r["time"] or 0),
                inp,
                cr,
                cw,
                out,
            )
        )
        seen_sessions.add(sid)

    # A call that is no longer there was cleaned up, not taken back: what it said stays counted.
    conn.executemany("DELETE FROM events WHERE id=?", void)
    insert_events(conn, events)
    upsert_sessions(conn, session_rows)
    meta_set_json(conn, "dsbot_sig_v1", sig)
    return {
        "files": 1,
        "events": len(events),
        "sessions": len(seen_sessions),
        "excluded": 0,
    }
