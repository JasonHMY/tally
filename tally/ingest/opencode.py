"""OpenCode ingestor: per-turn session_message + session_v2 fallback with fixed `id` key."""

import json
import os
import sqlite3
import traceback
from pathlib import Path

from ..config import HOME
from ..db import (
    insert_events,
    make_event,
    meta_json,
    meta_set,
    meta_set_json,
    readonly_sqlite,
    upsert_sessions,
)
from .utils import dedupe_paths, file_signature, is_dsbot_temp_dir, iso_ms, platform_data_candidates

OPENCODE_CANDIDATES = (
    HOME / ".local/share/opencode/opencode.db",
)


def _candidate_data_dirs():
    dirs = []
    env_dir = (os.environ.get("OPENCODE_DATA_DIR") or "").strip()
    if env_dir:
        dirs.append(Path(env_dir).expanduser())
    dirs.extend(platform_data_candidates("opencode", HOME))
    return dedupe_paths(dirs)


def _candidate_dbs():
    out = []
    env_db = (os.environ.get("TALLY_OPENCODE_DB") or "").strip()
    if env_db:
        out.append(Path(env_db).expanduser())
    for d in _candidate_data_dirs():
        out.append(d / "opencode.db")
    out.extend(OPENCODE_CANDIDATES)
    return dedupe_paths(out)


def _candidate_storage_dirs():
    return dedupe_paths(d / "storage/message" for d in _candidate_data_dirs())


SOURCE_META = [
    {
        "id": "opencode",
        "label": "OpenCode",
        "paths_fn": lambda: _candidate_dbs() + _candidate_storage_dirs(),
        "missing": "无本地日志",
        "missing_en": "No local logs found",
        "meta_excluded_key": "opencode_excluded_dsbot",
    }
]


def _resolve_db(db_path=None):
    if db_path:
        p = Path(db_path).expanduser()
        return p if p.is_file() else None
    for candidate in _candidate_dbs():
        if candidate.is_file():
            return candidate
    return None


def _resolve_storage_dir(storage_dir=None):
    if storage_dir is not None:
        p = Path(storage_dir).expanduser()
        msg_dir = p if p.name == "message" else (p / "message" if (p / "message").is_dir() else p / "storage/message")
        return msg_dir if msg_dir.is_dir() else None
    for cand in _candidate_storage_dirs():
        if cand.is_dir():
            return cand
    return None


def _ingest_json_storage(conn, msg_root):
    """Ingest legacy OpenCode JSON storage (`storage/message/<sid>/*.json`)."""
    storage_root = msg_root.parent
    sess_root = storage_root / "session"
    sess_meta = {}
    excluded_sessions = set()
    if sess_root.is_dir():
        for sf in sess_root.rglob("*.json"):
            try:
                sobj = json.loads(sf.read_text(encoding="utf-8", errors="ignore"))
            except (OSError, ValueError):
                continue
            if not isinstance(sobj, dict):
                continue
            sid = str(sobj.get("id") or sf.stem)
            directory = str(sobj.get("directory") or sobj.get("cwd") or "")
            if is_dsbot_temp_dir(directory):
                excluded_sessions.add(sid)
                continue
            sess_meta[sid] = (str(sobj.get("title") or ""), directory)

    msg_files = sorted(p for p in msg_root.rglob("*.json") if p.is_file())
    if not msg_files:
        meta_set(conn, "opencode_excluded_dsbot", len(excluded_sessions))
        return {"files": 0, "events": 0, "sessions": 0, "excluded": len(excluded_sessions)}

    total_events = 0
    seen_sessions = set()
    for mf in msg_files:
        try:
            sig = file_signature(mf)
        except OSError:
            continue
        meta_key = "opencode_json_v1:" + str(mf)
        if meta_json(conn, meta_key) == sig:
            continue
        try:
            obj = json.loads(mf.read_text(encoding="utf-8", errors="ignore"))
        except (OSError, ValueError):
            continue
        if not isinstance(obj, dict) or (obj.get("role") or obj.get("type") or "").lower() != "assistant":
            meta_set_json(conn, meta_key, sig)
            continue
        sid = str(obj.get("sessionID") or obj.get("sessionId") or mf.parent.name)
        if sid in excluded_sessions:
            meta_set_json(conn, meta_key, sig)
            continue
        tokens = obj.get("tokens")
        if not isinstance(tokens, dict):
            meta_set_json(conn, meta_key, sig)
            continue
        cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
        input_tokens = max(0, int(tokens.get("input") or 0))
        cache_read = max(0, int(cache.get("read") or 0))
        cache_write = max(0, int(cache.get("write") or 0))
        output = max(0, int(tokens.get("output") or 0)) + max(0, int(tokens.get("reasoning") or 0))
        raw_total = max(0, int(tokens.get("total") or 0))
        if raw_total > 0 and (input_tokens + output) == raw_total and (cache_read + cache_write) > 0:
            input_tokens = max(0, input_tokens - cache_read - cache_write)
        if not (input_tokens or cache_read or cache_write or output):
            meta_set_json(conn, meta_key, sig)
            continue
        model_id = str(obj.get("modelID") or "").strip()
        provider = str(obj.get("providerID") or "").strip()
        if not model_id:
            p2, m2 = _parse_model_obj(obj.get("model"))
            provider = provider or p2
            model_id = m2
        time_obj = obj.get("time") if isinstance(obj.get("time"), dict) else {}
        ts_ms = iso_ms(time_obj.get("created") or obj.get("time_created"))
        completed_ms = iso_ms(time_obj.get("completed") or time_obj.get("streamed"))
        first_tok_ms = iso_ms(time_obj.get("firstToken"))
        dur_ms = (completed_ms - ts_ms) if (ts_ms and completed_ms and completed_ms > ts_ms) else None
        ttft_ms = (first_tok_ms - ts_ms) if (ts_ms and first_tok_ms and first_tok_ms > ts_ms) else None
        cost = None
        if obj.get("cost") is not None:
            try:
                cv = float(obj["cost"])
                if cv > 0:
                    cost = cv
            except (TypeError, ValueError):
                pass
        mid = str(obj.get("id") or mf.stem)
        insert_events(conn, [
            make_event(
                "opencode:json:%s" % mid,
                "opencode",
                sid,
                "OpenCode",
                provider or "opencode",
                model_id or "unknown",
                "turn",
                ts_ms,
                input_tokens,
                cache_read,
                cache_write,
                output,
                reported_cost=cost,
                duration_ms=dur_ms,
                ttft_ms=ttft_ms,
            )
        ])
        title, directory = sess_meta.get(sid, ("", ""))
        upsert_sessions(conn, [("opencode", sid, title, directory)])
        meta_set_json(conn, meta_key, sig)
        total_events += 1
        seen_sessions.add(sid)

    meta_set(conn, "opencode_excluded_dsbot", len(excluded_sessions))
    return {
        "files": len(msg_files),
        "events": total_events,
        "sessions": len(seen_sessions),
        "excluded": len(excluded_sessions),
    }


def _parse_model_obj(raw):
    provider, model_id = "opencode", "unknown"
    obj = raw
    if isinstance(raw, str):
        try:
            obj = json.loads(raw or "{}")
        except ValueError:
            obj = {}
    if isinstance(obj, dict):
        provider = obj.get("providerID") or obj.get("provider") or provider
        # OpenCode session_v2 & assistant session_message use `id`; user metadata uses `modelID`.
        model_id = obj.get("id") or obj.get("modelID") or model_id
    return provider, model_id


def _message_event(row, valid_sessions):
    sid = row["session_id"]
    try:
        data = json.loads(row["data"] or "{}")
    except ValueError:
        return None
    role = (data.get("role") or data.get("type") or "").lower()
    if role and role != "assistant":
        return None
    tokens = data.get("tokens")
    if not isinstance(tokens, dict):
        return None
    cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
    input_tokens = int(tokens.get("input") or 0)
    cache_read = int(cache.get("read") or 0)
    cache_write = int(cache.get("write") or 0)
    output = int(tokens.get("output") or 0) + int(tokens.get("reasoning") or 0)
    if not (input_tokens or cache_read or cache_write or output):
        return None
    provider, model_id = _parse_model_obj(data.get("model"))
    if model_id == "unknown" and data.get("modelID"):
        model_id = str(data.get("modelID")).strip()
        provider = str(data.get("providerID") or provider).strip() or provider
    if model_id == "unknown" and sid in valid_sessions:
        provider, model_id = _parse_model_obj(valid_sessions[sid]["model"])
    time_obj = data.get("time") if isinstance(data.get("time"), dict) else {}
    ts_ms = iso_ms(time_obj.get("created") or row["time_created"])
    completed_ms = iso_ms(time_obj.get("completed") or time_obj.get("streamed"))
    first_tok_ms = iso_ms(time_obj.get("firstToken"))
    dur_ms = (completed_ms - ts_ms) if (ts_ms and completed_ms and completed_ms > ts_ms) else None
    ttft_ms = (first_tok_ms - ts_ms) if (ts_ms and first_tok_ms and first_tok_ms > ts_ms) else None
    return make_event(
        "opencode:msg:%s" % row["id"],
        "opencode",
        sid,
        "OpenCode",
        provider,
        model_id,
        "turn",
        ts_ms,
        input_tokens,
        cache_read,
        cache_write,
        output,
        duration_ms=dur_ms,
        ttft_ms=ttft_ms,
    )


def _fallback_event(row):
    sid = row["id"]
    input_tokens = int(row["tokens_input"] or 0)
    cache_read = int(row["tokens_cache_read"] or 0)
    cache_write = int(row["tokens_cache_write"] or 0)
    output = int(row["tokens_output"] or 0) + int(row["tokens_reasoning"] or 0)
    if not (input_tokens or cache_read or cache_write or output):
        return None
    provider, model_id = _parse_model_obj(row["model"])
    return make_event(
        "opencode:%s" % sid,
        "opencode",
        sid,
        "OpenCode",
        provider,
        model_id,
        "session",
        iso_ms(row["time_created"]),
        input_tokens,
        cache_read,
        cache_write,
        output,
    )


def ingest(conn, db_path=None, storage_dir=None):
    """Ingest OpenCode SQLite DB (session_message/message/session_v2) or legacy JSON storage.

    Uses `time_updated` cursors on the modern schema so active OpenCode sessions only
    upsert changed assistant messages instead of rewriting the full event history.
    """
    if storage_dir is not None and db_path is None:
        msg_root = _resolve_storage_dir(storage_dir)
        if not msg_root:
            return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}
        return _ingest_json_storage(conn, msg_root)

    target = _resolve_db(db_path)
    if not target:
        if db_path is None:
            msg_root = _resolve_storage_dir()
            if msg_root:
                return _ingest_json_storage(conn, msg_root)
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}

    try:
        sig = file_signature(target)
    except OSError:
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}

    try:
        target_key = str(target.resolve())
    except OSError:
        target_key = str(target)
    cursor = meta_json(conn, "opencode_cursor_v2")
    if meta_json(conn, "opencode_sig_v2") == sig and cursor and cursor.get("db") == target_key:
        return {"files": 1, "events": 0, "sessions": 0, "excluded": 0}

    try:
        src = readonly_sqlite(target, timeout=5)
        try:
            tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            session_rows = []
            if "session_v2" in tables:
                session_cols = {r[1] for r in src.execute("PRAGMA table_info(session_v2)")}
                tu_c = "time_updated" if "time_updated" in session_cols else "0 AS time_updated"
                session_rows = src.execute(
                    "SELECT id, title, directory, model, tokens_input, tokens_output, tokens_reasoning, "
                    "tokens_cache_read, tokens_cache_write, time_created, %s FROM session_v2" % tu_c
                ).fetchall()
            elif "session" in tables:
                cols = {r[1] for r in src.execute("PRAGMA table_info(session)")}
                if "id" in cols:
                    title_c = "title" if "title" in cols else "'' AS title"
                    dir_c = "directory" if "directory" in cols else "'' AS directory"
                    tc_c = "time_created" if "time_created" in cols else "0 AS time_created"
                    session_rows = src.execute(
                        "SELECT id, %s, %s, '' AS model, 0 AS tokens_input, 0 AS tokens_output, "
                        "0 AS tokens_reasoning, 0 AS tokens_cache_read, 0 AS tokens_cache_write, %s, "
                        "0 AS time_updated FROM session" % (title_c, dir_c, tc_c)
                    ).fetchall()

            msg_rows = []
            msg_count = 0
            has_msg_updated = False
            incremental = False
            if "session_message" in tables:
                msg_cols = {r[1] for r in src.execute("PRAGMA table_info(session_message)")}
                has_msg_updated = "time_updated" in msg_cols
                has_sess_updated = "time_updated" in session_cols if "session_v2" in tables else False
                msg_count = src.execute(
                    "SELECT COUNT(*) FROM session_message WHERE type='assistant'"
                ).fetchone()[0]
                sess_count = len(session_rows)
                if (
                    cursor
                    and cursor.get("db") == target_key
                    and cursor.get("kind") == "session_message"
                    and has_msg_updated
                    and has_sess_updated
                ):
                    prev_msg = cursor.get("msg_count")
                    prev_sess = cursor.get("sess_count")
                    deleted = (
                        isinstance(prev_msg, int) and msg_count < prev_msg
                    ) or (
                        isinstance(prev_sess, int) and sess_count < prev_sess
                    )
                    incremental = not deleted
                tu_m = "time_updated" if has_msg_updated else "0 AS time_updated"
                if incremental:
                    last_msg = int(cursor.get("max_msg_updated") or 0)
                    msg_rows = src.execute(
                        "SELECT id, session_id, time_created, time_updated, data FROM session_message "
                        "WHERE type='assistant' AND time_updated >= ?",
                        (last_msg,),
                    ).fetchall()
                else:
                    msg_rows = src.execute(
                        "SELECT id, session_id, time_created, %s, data FROM session_message WHERE type='assistant'" % tu_m
                    ).fetchall()
            elif "message" in tables:
                mcols = {r[1] for r in src.execute("PRAGMA table_info(message)")}
                if {"id", "session_id", "data"} <= mcols:
                    tc_c = "time_created" if "time_created" in mcols else "0 AS time_created"
                    msg_rows = src.execute(
                        "SELECT id, session_id, %s, 0 AS time_updated, data FROM message" % tc_c
                    ).fetchall()
        finally:
            src.close()
    except sqlite3.Error:
        traceback.print_exc()
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0, "error": True}

    sess_last = int(cursor.get("max_sess_updated") or 0) if incremental else 0
    excluded_sessions = set()
    valid_sessions = {}
    session_meta_rows = []
    changed_excluded = set()
    for row in session_rows:
        sid = row["id"]
        directory = row["directory"] or ""
        if is_dsbot_temp_dir(directory):
            excluded_sessions.add(sid)
            if incremental and int(row["time_updated"] or 0) >= sess_last:
                changed_excluded.add(sid)
            continue
        valid_sessions[sid] = row
        if not incremental or int(row["time_updated"] or 0) >= sess_last:
            session_meta_rows.append(("opencode", sid, row["title"] or "", directory))

    events = []
    sessions_with_msgs = set()
    changed_msg_sids = set()
    stale_ids = []

    # 1. Per-turn assistant messages from session_message
    for row in msg_rows:
        sid = row["session_id"]
        ev = None if sid in excluded_sessions else _message_event(row, valid_sessions)
        if ev is None:
            if incremental:
                stale_ids.append("opencode:msg:%s" % row["id"])
            continue
        events.append(ev)
        sessions_with_msgs.add(sid)
        changed_msg_sids.add(sid)

    # 2. Fallback to session_v2 for any session that has token totals but no message rows
    fallback_rows = session_rows if not incremental else [
        row for row in session_rows
        if row["id"] in valid_sessions and int(row["time_updated"] or 0) >= sess_last
    ]
    for row in fallback_rows:
        sid = row["id"]
        if sid in sessions_with_msgs:
            continue
        if incremental:
            prior = conn.execute(
                "SELECT 1 FROM events WHERE source='opencode' AND session=? AND calls>0 "
                "AND id LIKE 'opencode:msg:%' LIMIT 1",
                (sid,),
            ).fetchone()
            if prior:
                # Session gained per-turn rows since the previous sync; drop stale fallback.
                conn.execute("DELETE FROM events WHERE source='opencode' AND id=?", ("opencode:%s" % sid,))
                continue
        ev = _fallback_event(row)
        if ev is not None:
            events.append(ev)

    if incremental:
        for sid in changed_excluded:
            conn.execute("DELETE FROM events WHERE source='opencode' AND session=?", (sid,))
            conn.execute("DELETE FROM sessions WHERE source='opencode' AND id=?", (sid,))
        for ev_id in stale_ids:
            conn.execute("DELETE FROM events WHERE source='opencode' AND id=?", (ev_id,))
        for sid in changed_msg_sids:
            conn.execute("DELETE FROM events WHERE source='opencode' AND id=?", ("opencode:%s" % sid,))
    else:
        conn.execute("DELETE FROM events WHERE source='opencode'")
        conn.execute("DELETE FROM sessions WHERE source='opencode'")
    insert_events(conn, events)
    upsert_sessions(conn, session_meta_rows)
    meta_set(conn, "opencode_excluded_dsbot", len(excluded_sessions))
    meta_set_json(conn, "opencode_sig_v2", sig)

    if "session_message" in tables and has_msg_updated and "session_v2" in tables and "time_updated" in session_cols:
        msg_max = max((int(row["time_updated"] or 0) for row in msg_rows), default=0)
        if incremental:
            msg_max = max(msg_max, int(cursor.get("max_msg_updated") or 0))
        sess_max = max((int(row["time_updated"] or 0) for row in session_rows), default=0)
        meta_set_json(conn, "opencode_cursor_v2", {
            "db": target_key,
            "kind": "session_message",
            "max_msg_updated": msg_max,
            "max_sess_updated": sess_max,
            "msg_count": msg_count,
            "sess_count": len(session_rows),
        })
    else:
        meta_set_json(conn, "opencode_cursor_v2", {"db": target_key, "kind": "full"})

    return {
        "files": 1,
        "events": len(events),
        "sessions": len(sessions_with_msgs) + sum(1 for e in events if e[8] == "session"),
        "excluded": len(excluded_sessions),
    }
