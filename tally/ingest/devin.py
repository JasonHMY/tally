"""Devin CLI / Desktop ingestor: generation_model priority, SWE-2.1 / SWE-2 Flash, DS Bot temp exclusion.

Limit: a row changed below the cursor is seen only when its session's `last_activity_at` changed with it.
"""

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
    meta_json,
    meta_set,
    meta_set_json,
    readonly_sqlite,
    upsert_sessions,
)
from .utils import (
    BadRecord, file_signature, has_numbers, is_dsbot_temp_dir, json_object, name_of, one_record, platform_data_candidates,
    text_of, timed, token_count, whole,
)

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

# row_id alone misses a row that changed: a session whose own last activity is not the one seen last is read again.
DEVIN_QUERY = """
    SELECT row_id, session_id, created_at,
           json_extract(chat_message, '$.metadata.request_id') AS req,
           json_extract(chat_message, '$.metadata.metrics') AS metrics,
           json_extract(chat_message, '$.metadata.generation_model') AS gen_model,
           json_extract(chat_message, '$.metadata.response_dimensions') AS dims
    FROM message_nodes
    WHERE (row_id > ? OR session_id IN (SELECT value FROM json_each(?)))
      AND json_extract(chat_message, '$.role') = 'assistant'
      AND json_extract(chat_message, '$.metadata.metrics') IS NOT NULL
"""


def _dim_model(raw_dims):
    if not raw_dims:
        return ""
    try:
        for dim in json.loads(raw_dims):
            if dim.get("uid") == "model":
                val = ((dim.get("kind") or {}).get("Metric") or {}).get("value")
                if val:
                    return text_of(val)
    except (TypeError, ValueError, AttributeError, RecursionError):  # only a hint: the session's model stands in
        pass
    return ""


def ingest(conn, db_path=None):
    """Ingest Devin CLI / Desktop sessions.db incrementally."""
    target = _resolve_db(db_path)
    if not target:
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}

    try:
        sig = file_signature(target)
    except OSError:
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}

    try:
        src = readonly_sqlite(target, timeout=10)
        try:
            session_models = {}
            session_rows = []
            excluded_sessions = set()
            for row in src.execute("SELECT id, title, model, working_directory FROM sessions"):
                sid = row["id"]
                wd = text_of(row["working_directory"])
                if is_dsbot_temp_dir(wd):
                    excluded_sessions.add(sid)
                    continue
                session_models[sid] = text_of(row["model"])
                session_rows.append(("devin", sid, text_of(row["title"]), wd))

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

            columns = {r[1] for r in src.execute("PRAGMA table_info(sessions)")}
            activity = "last_activity_at" if "last_activity_at" in columns else None
            # v4: rows that changed below the cursor were missed. One full read puts them right.
            last = int(meta_get(conn, "devin_max_row_v4") or 0)
            newest = src.execute("SELECT MAX(row_id) FROM message_nodes").fetchone()[0] or 0
            if newest < last:
                last = 0  # rows were cleaned up or the database is another one: read it whole, take nothing away
            seen = meta_json(conn, "devin_activity_v2") or {}  # v2: per session, not the newest of the database
            stamps = []
            if activity:
                stamps = src.execute("SELECT id, %s FROM sessions" % activity).fetchall()
            active = {str(sid): at for sid, at in stamps}
            moved = json.dumps([sid for sid, at in stamps if seen.get(str(sid)) != at])
            changed = meta_json(conn, "devin_sig_v1") != sig
            if not activity and changed:
                last = 0  # nothing says what changed

            max_row = last
            batch = []
            total_events = 0
            rows = src.execute(DEVIN_QUERY, (last, moved)) if changed or not last else ()
            for row in rows:
                max_row = max(max_row, int(row["row_id"]))
                sid = row["session_id"]
                if sid in excluded_sessions:
                    continue
                event = None
                with one_record(conn, "devin"):
                    metrics = json_object(row["metrics"]) if isinstance(row["metrics"], str) else None
                    if metrics is None:
                        raise BadRecord("no metrics")
                    # Prefer structured metadata.generation_model (100% present, distinguishes SWE-2 Flash),
                    # then response_dimensions, then session default.
                    gen_fp = name_of(row["gen_model"]).strip()
                    raw_model = (
                        gen_fp
                        or _dim_model(row["dims"])
                        or session_models.get(sid)
                        or "unknown"
                    )
                    created = whole(row["created_at"])
                    if 0 < created < 10**11:
                        created *= 1000
                    event = timed(make_event(
                        "devin:%s" % (row["req"] or "row:%s" % row["row_id"]),
                        "devin",
                        name_of(sid),
                        "Devin",
                        "devin",
                        raw_model,
                        "turn",
                        created,
                        token_count(metrics.get("input_tokens")),
                        token_count(metrics.get("cache_read_tokens")),
                        token_count(metrics.get("cache_creation_tokens")),
                        token_count(metrics.get("output_tokens")),
                        raw_model=raw_model,
                        fingerprint=gen_fp or raw_model,
                        duration_ms=metrics.get("total_time_ms"),
                        ttft_ms=metrics.get("ttft_ms"),
                    ))
                if not event:
                    continue
                if not has_numbers(event):
                    continue  # a second copy of a call may carry no numbers, so it takes nothing back
                batch.append(event)
                total_events += 1
                if len(batch) >= 1000:
                    insert_events(conn, batch)
                    batch = []
            insert_events(conn, batch)
            meta_set(conn, "devin_max_row_v4", max_row)
            meta_set_json(conn, "devin_activity_v2", active)
            meta_set_json(conn, "devin_sig_v1", sig)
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
