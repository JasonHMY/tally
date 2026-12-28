"""Devin CLI / Desktop ingestor: generation_model priority, SWE-2.1 / SWE-2 Flash, DS Bot temp exclusion."""

import json
import os
import sqlite3
import traceback
from pathlib import Path

from ..config import HOME
from ..db import (
    insert_events,
    make_event,
    meta_get,
    meta_set,
    readonly_sqlite,
    upsert_sessions,
)
from .utils import has_numbers, is_dsbot_temp_dir, platform_data_candidates

DEVIN_DB = HOME / ".local/share/devin/cli/sessions.db"


def _candidate_dbs():
    out = []
    env_db = (os.environ.get("TALLY_DEVIN_DB") or "").strip()
    if env_db:
        out.append(Path(env_db).expanduser())
    out.extend(platform_data_candidates("devin/cli/sessions.db", HOME))
    return out


def _resolve_db(db_path=None):
    if db_path is not None:
        p = Path(db_path).expanduser()
        return p if p.exists() else None
    for candidate in _candidate_dbs():
        if candidate.exists():
            return candidate
    return None


SOURCE_META = [
    {
        "id": "devin",
        "label": "Devin",
        "paths_fn": _candidate_dbs,
        "missing": "无本地会话库",
        "missing_en": "No local sessions DB found",
        "meta_excluded_key": "devin_excluded_dsbot",
    }
]

DEVIN_QUERY = """
    SELECT row_id, session_id, created_at,
           json_extract(chat_message, '$.metadata.request_id') AS req,
           json_extract(chat_message, '$.metadata.metrics') AS metrics,
           json_extract(chat_message, '$.metadata.generation_model') AS gen_model,
           json_extract(chat_message, '$.metadata.response_dimensions') AS dims
    FROM message_nodes
    WHERE row_id > ?
      AND json_extract(chat_message, '$.role') = 'assistant'
      AND json_extract(chat_message, '$.metadata.metrics') IS NOT NULL
    ORDER BY row_id
"""


def _dim_model(raw_dims):
    if not raw_dims:
        return ""
    try:
        for dim in json.loads(raw_dims):
            if dim.get("uid") == "model":
                val = ((dim.get("kind") or {}).get("Metric") or {}).get("value")
                if val:
                    return str(val)
    except (TypeError, ValueError):
        pass
    return ""


def ingest(conn, db_path=None):
    """Ingest Devin CLI / Desktop sessions.db incrementally."""
    target = _resolve_db(db_path)
    if not target:
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}

    try:
        src = readonly_sqlite(target, timeout=10)
        try:
            session_models = {}
            session_rows = []
            excluded_sessions = set()
            for row in src.execute("SELECT id, title, model, working_directory FROM sessions"):
                sid = row["id"]
                wd = row["working_directory"] or ""
                if is_dsbot_temp_dir(wd):
                    excluded_sessions.add(sid)
                    continue
                session_models[sid] = row["model"] or ""
                session_rows.append(("devin", sid, row["title"] or "", wd))

            upsert_sessions(conn, session_rows)
            meta_set(conn, "devin_excluded_dsbot", len(excluded_sessions))

            if excluded_sessions:
                placeholders = ",".join("?" * len(excluded_sessions))
                conn.execute(
                    "DELETE FROM events WHERE source='devin' AND session IN (%s)" % placeholders,
                    tuple(excluded_sessions),
                )
                conn.execute(
                    "DELETE FROM sessions WHERE source='devin' AND id IN (%s)" % placeholders,
                    tuple(excluded_sessions),
                )

            raw_last = meta_get(conn, "devin_max_row_v3")
            if raw_last is None:
                # Re-ingest Devin once after SWE-2.1 normalization fix so prior swe-2-1-* rows split out of swe-2.
                conn.execute("DELETE FROM events WHERE source='devin'")
                last = 0
            else:
                last = int(raw_last or 0)
            newest = src.execute("SELECT MAX(row_id) FROM message_nodes").fetchone()[0] or 0
            if newest < last:
                # Database was replaced; wipe stale Devin events before full re-ingest.
                conn.execute("DELETE FROM events WHERE source='devin'")
                last = 0

            max_row = last
            batch = []
            total_events = 0
            for row in src.execute(DEVIN_QUERY, (last,)):
                max_row = max(max_row, int(row["row_id"]))
                sid = row["session_id"]
                if sid in excluded_sessions:
                    continue
                try:
                    metrics = json.loads(row["metrics"])
                except (TypeError, ValueError):
                    continue
                # Prefer structured metadata.generation_model (100% present, distinguishes SWE-2 Flash),
                # then response_dimensions, then session default.
                gen_fp = (row["gen_model"] or "").strip()
                raw_model = (
                    gen_fp
                    or _dim_model(row["dims"])
                    or session_models.get(sid)
                    or "unknown"
                )
                created = int(row["created_at"] or 0)
                if 0 < created < 10**11:
                    created *= 1000
                event = make_event(
                    "devin:%s" % (row["req"] or "row:%s" % row["row_id"]),
                    "devin",
                    sid,
                    "Devin",
                    "devin",
                    raw_model,
                    "turn",
                    created,
                    int(metrics.get("input_tokens") or 0),
                    int(metrics.get("cache_read_tokens") or 0),
                    int(metrics.get("cache_creation_tokens") or 0),
                    int(metrics.get("output_tokens") or 0),
                    raw_model=raw_model,
                    fingerprint=gen_fp or raw_model,
                    duration_ms=metrics.get("total_time_ms"),
                    ttft_ms=metrics.get("ttft_ms"),
                )
                if not has_numbers(event):
                    continue
                batch.append(event)
                total_events += 1
                if len(batch) >= 1000:
                    insert_events(conn, batch)
                    batch = []
            insert_events(conn, batch)
            meta_set(conn, "devin_max_row_v3", max_row)
        finally:
            src.close()
        return {
            "files": 1,
            "events": total_events,
            "sessions": len(session_rows),
            "excluded": len(excluded_sessions),
        }
    except sqlite3.Error:
        traceback.print_exc()
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0, "error": True}
