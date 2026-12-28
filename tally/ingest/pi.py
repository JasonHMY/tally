"""Pi & Oh My Pi (OMP) coding agent ingestors: tree-structured JSONL sessions (incremental)."""

import json
import re
from pathlib import Path

from ..config import HOME
from ..db import insert_events, make_event, meta_json, meta_set, meta_set_json, upsert_sessions
from .utils import dedupe_paths, env_paths, is_dsbot_temp_dir, iso_ms, read_new_lines

PI_SESSIONS = HOME / ".pi/agent/sessions"
OMP_SESSIONS = HOME / ".omp/agent/sessions"
SESSION_UUID_RE = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})")


def _candidate_roots_for(default_path, session_env_vars, dir_env_vars):
    raw = []
    for var in session_env_vars:
        raw.extend(env_paths(var))
    for var in dir_env_vars:
        for p in env_paths(var):
            if p.name == "sessions":
                raw.append(p)
            elif (p / "agent/sessions").exists():
                raw.append(p / "agent/sessions")
            else:
                raw.append(p / "sessions")
    raw.append(default_path)
    return dedupe_paths(raw)


def _resolve_root_for(sessions_root, default_path, session_env_vars, dir_env_vars):
    if sessions_root is not None:
        return Path(sessions_root).expanduser()
    cands = _candidate_roots_for(default_path, session_env_vars, dir_env_vars)
    for cand in cands:
        if cand.exists():
            return cand
    return cands[0]


def _candidate_roots():
    return _candidate_roots_for(
        PI_SESSIONS,
        ("PI_CODING_AGENT_SESSION_DIR",),
        ("TALLY_PI_DIR", "PI_CODING_AGENT_DIR"),
    )


def _omp_candidate_roots():
    return _candidate_roots_for(
        OMP_SESSIONS,
        ("OMP_CODING_AGENT_SESSION_DIR",),
        ("TALLY_OMP_DIR", "OMP_CODING_AGENT_DIR"),
    )


SOURCE_META = [
    {
        "id": "pi",
        "label": "Pi",
        "paths_fn": _candidate_roots,
        "missing": "无本地会话日志",
        "missing_en": "No local session logs found",
        "meta_excluded_key": "pi_excluded_dsbot",
    },
    {
        "id": "omp",
        "label": "OMP",
        "paths_fn": _omp_candidate_roots,
        "missing": "无本地会话日志",
        "missing_en": "No local session logs found",
        "meta_excluded_key": "omp_excluded_dsbot",
    },
]


def _session_id_from_path(path):
    m = SESSION_UUID_RE.search(Path(path).name)
    return m.group(1) if m else Path(path).stem


def _extract_usage(usage):
    """Return (input, cache_read, cache_write, cache_write_1h, output, reported_cost) or None."""
    if not isinstance(usage, dict):
        return None
    inp = int(usage.get("input") or 0)
    cr = int(usage.get("cacheRead") or 0)
    cw = int(usage.get("cacheWrite") or 0)
    cw1 = int(usage.get("cacheWrite1h") or 0)
    out = int(usage.get("output") or 0)

    reported_cost = None
    cost_obj = usage.get("cost")
    if isinstance(cost_obj, dict) and cost_obj.get("totalFromProvider") is True:
        try:
            total = float(cost_obj.get("total") or 0.0)
        except (TypeError, ValueError):
            total = 0.0
        if total > 0:
            reported_cost = total

    if not (inp or cr or cw or out or reported_cost is not None):
        return None
    return inp, cr, cw, cw1, out, reported_cost


def _discover_pi_files(sessions_root):
    if not sessions_root.exists():
        return [], 0
    excluded_dirs = 0
    try:
        for entry in sessions_root.iterdir():
            if entry.is_dir() and is_dsbot_temp_dir(entry.name):
                excluded_dirs += 1
    except OSError:
        pass

    files = []
    for p in sorted(sessions_root.rglob("*.jsonl")):
        try:
            rel = str(p.relative_to(sessions_root))
        except ValueError:
            rel = str(p)
        if is_dsbot_temp_dir(rel):
            continue
        files.append(p)
    return files, excluded_dirs


def _ingest_pi_tree(conn, root, source="pi", agent="Pi"):
    """Ingest a Pi-compatible tree-JSONL sessions directory incrementally with clean rebuild on rewrite."""
    if not root.exists():
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}

    meta_prefix = "%s_file_v1:" % source
    excl_list_key = "%s_excluded_sessions_v1" % source
    excl_count_key = "%s_excluded_dsbot" % source
    id_prefix = "%s:" % source

    files, excluded_dirs = _discover_pi_files(root)

    # Phase 1: detect appends or truncations/rewrites
    pending = []
    rewritten = False
    for path in files:
        key = meta_prefix + str(path)
        state = meta_json(conn, key) or {
            "offset": 0,
            "line": 0,
            "session": _session_id_from_path(path),
            "cwd": "",
            "title": "",
            "model": "",
            "provider": "",
            "excluded": False,
        }
        try:
            lines, offset, reset = read_new_lines(path, state["offset"])
        except OSError:
            continue
        if reset:
            rewritten = True
        if lines or reset:
            pending.append((path, state, lines, offset))

    if rewritten:
        conn.execute("DELETE FROM events WHERE source=?", (source,))
        conn.execute("DELETE FROM sessions WHERE source=?", (source,))
        conn.execute("DELETE FROM meta WHERE k LIKE ?", (meta_prefix + "%",))
        pending = []
        for path in files:
            try:
                lines, offset, _ = read_new_lines(path, 0)
            except OSError:
                continue
            if lines:
                pending.append(
                    (
                        path,
                        {
                            "offset": 0,
                            "line": 0,
                            "session": _session_id_from_path(path),
                            "cwd": "",
                            "title": "",
                            "model": "",
                            "provider": "",
                            "excluded": False,
                        },
                        lines,
                        offset,
                    )
                )

    total_events = 0
    seen_sessions = set()
    excluded_sessions = set(meta_json(conn, excl_list_key) or []) if not rewritten else set()

    for path, state, lines, offset in pending:
        try:
            fallback_ms = int(path.stat().st_mtime * 1000)
        except OSError:
            fallback_ms = 0

        session = state.get("session") or _session_id_from_path(path)
        cwd = state.get("cwd") or ""
        title = state.get("title") or ""
        cur_model = state.get("model") or ""
        cur_provider = state.get("provider") or ""
        excluded = bool(state.get("excluded"))
        line_no = int(state.get("line") or 0)
        events = {}

        for raw in lines:
            idx = line_no
            line_no += 1
            if (
                b'"usage"' not in raw
                and b'"session"' not in raw
                and b'"session_info"' not in raw
                and b'"model_change"' not in raw
            ):
                continue
            try:
                obj = json.loads(raw)
            except ValueError:
                continue

            typ = obj.get("type")
            if typ == "session":
                if obj.get("id"):
                    session = str(obj["id"])
                if obj.get("cwd"):
                    cwd = str(obj["cwd"])
                    if is_dsbot_temp_dir(cwd):
                        excluded = True
                continue

            if typ == "session_info":
                name = (obj.get("name") or "").strip()
                if name:
                    title = name
                continue

            if typ == "model_change":
                if obj.get("modelId"):
                    cur_model = str(obj["modelId"])
                if obj.get("provider"):
                    cur_provider = str(obj["provider"])
                continue

            if excluded:
                continue

            if typ == "message":
                msg = obj.get("message") or {}
                role = msg.get("role")
                if role == "assistant":
                    parsed = _extract_usage(msg.get("usage"))
                    req_model = (msg.get("model") or cur_model or "").strip()
                    resp_model = (msg.get("responseModel") or "").strip()
                    raw_model = resp_model or req_model
                    raw_prov = (msg.get("provider") or cur_provider or source).strip()
                    if req_model:
                        cur_model = req_model
                    elif resp_model:
                        cur_model = resp_model
                    if raw_prov:
                        cur_provider = raw_prov
                    if not parsed:
                        continue
                    inp, cr, cw, cw1, out, rc = parsed
                    entry_id = obj.get("id") or msg.get("responseId") or ("line%d" % idx)
                    ts_ms = iso_ms(obj.get("timestamp")) or iso_ms(msg.get("timestamp")) or fallback_ms
                    dur_ms = msg.get("durationMs") if msg.get("durationMs") is not None else obj.get("durationMs")
                    ev = make_event(
                        "%s%s:%s" % (id_prefix, session, entry_id),
                        source,
                        session,
                        agent,
                        raw_prov or source,
                        raw_model or "unknown",
                        "turn",
                        ts_ms,
                        inp,
                        cr,
                        cw,
                        out,
                        cache_write_1h=cw1,
                        reported_cost=rc,
                        raw_model=req_model or raw_model or "unknown",
                        fingerprint=resp_model or req_model or "unknown",
                        duration_ms=dur_ms,
                    )
                    events[ev[0]] = ev
                elif role == "toolResult":
                    parsed = _extract_usage(msg.get("usage"))
                    if not parsed:
                        continue
                    inp, cr, cw, cw1, out, rc = parsed
                    entry_id = obj.get("id") or ("line%d" % idx)
                    ts_ms = iso_ms(obj.get("timestamp")) or iso_ms(msg.get("timestamp")) or fallback_ms
                    dur_ms = msg.get("durationMs") if msg.get("durationMs") is not None else obj.get("durationMs")
                    ev = make_event(
                        "%s%s:%s" % (id_prefix, session, entry_id),
                        source,
                        session,
                        agent,
                        (msg.get("provider") or cur_provider or source).strip(),
                        (msg.get("model") or cur_model or "unknown").strip(),
                        "tool",
                        ts_ms,
                        inp,
                        cr,
                        cw,
                        out,
                        cache_write_1h=cw1,
                        reported_cost=rc,
                        duration_ms=dur_ms,
                    )
                    events[ev[0]] = ev
                continue

            if typ in ("compaction", "branch_summary"):
                parsed = _extract_usage(obj.get("usage"))
                if not parsed:
                    continue
                inp, cr, cw, cw1, out, rc = parsed
                entry_id = obj.get("id") or ("line%d" % idx)
                ts_ms = iso_ms(obj.get("timestamp")) or fallback_ms
                kind = "compaction" if typ == "compaction" else "summary"
                ev = make_event(
                    "%s%s:%s" % (id_prefix, session, entry_id),
                    source,
                    session,
                    agent,
                    (obj.get("provider") or cur_provider or source).strip(),
                    (obj.get("model") or cur_model or "unknown").strip(),
                    kind,
                    ts_ms,
                    inp,
                    cr,
                    cw,
                    out,
                    cache_write_1h=cw1,
                    reported_cost=rc,
                    duration_ms=obj.get("durationMs"),
                )
                events[ev[0]] = ev
                continue

            if typ == "usage":
                parsed = _extract_usage(obj.get("usage"))
                if not parsed:
                    continue
                inp, cr, cw, cw1, out, rc = parsed
                entry_id = obj.get("id") or ("line%d" % idx)
                ts_ms = iso_ms(obj.get("timestamp")) or fallback_ms
                ev = make_event(
                    "%s%s:%s" % (id_prefix, session, entry_id),
                    source,
                    session,
                    agent,
                    (obj.get("provider") or cur_provider or source).strip(),
                    (obj.get("model") or cur_model or "unknown").strip(),
                    "turn",
                    ts_ms,
                    inp,
                    cr,
                    cw,
                    out,
                    cache_write_1h=cw1,
                    reported_cost=rc,
                    duration_ms=obj.get("durationMs"),
                )
                events[ev[0]] = ev

        if excluded:
            excluded_sessions.add(session)
            conn.execute("DELETE FROM events WHERE source=? AND session=?", (source, session))
            conn.execute("DELETE FROM sessions WHERE source=? AND id=?", (source, session))
        else:
            insert_events(conn, events.values())
            if events or title or cwd:
                upsert_sessions(conn, [(source, session, title, cwd)])
            if events:
                total_events += len(events)
                seen_sessions.add(session)

        meta_set_json(
            conn,
            meta_prefix + str(path),
            {
                "offset": offset,
                "line": line_no,
                "session": session,
                "cwd": cwd,
                "title": title,
                "model": cur_model,
                "provider": cur_provider,
                "excluded": excluded,
            },
        )

    meta_set_json(conn, excl_list_key, sorted(excluded_sessions))
    excluded_total = excluded_dirs + len(excluded_sessions)
    meta_set(conn, excl_count_key, excluded_total)
    return {
        "files": len(files),
        "events": total_events,
        "sessions": len(seen_sessions),
        "excluded": excluded_total,
    }


def ingest(conn, sessions_root=None):
    """Ingest Pi JSONL session logs incrementally with clean rebuild on rewrite."""
    root = _resolve_root_for(
        sessions_root,
        PI_SESSIONS,
        ("PI_CODING_AGENT_SESSION_DIR",),
        ("TALLY_PI_DIR", "PI_CODING_AGENT_DIR"),
    )
    return _ingest_pi_tree(conn, root, source="pi", agent="Pi")


def ingest_omp(conn, sessions_root=None):
    """Ingest Oh My Pi (`omp`) JSONL session logs incrementally."""
    root = _resolve_root_for(
        sessions_root,
        OMP_SESSIONS,
        ("OMP_CODING_AGENT_SESSION_DIR",),
        ("TALLY_OMP_DIR", "OMP_CODING_AGENT_DIR"),
    )
    return _ingest_pi_tree(conn, root, source="omp", agent="OMP")
