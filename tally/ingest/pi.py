"""Pi, Oh My Pi (OMP) and Step Code ingestors: tree-structured JSONL sessions (incremental).

Step Code (StepFun's `step`, checked against the source of stepfun-ai/Step-Code) is built on Pi and keeps the same log.

A forked or branched session starts with copies of its parent's entries, so a call is known by its entry and time, not
by its session. Limit: an entry without an id or a time of its own keeps the session in its id, and counts again in a
fork; one with neither is known by its line, and a rewrite can put another call in its place. Until every machine runs
this, one that does not still sends the old `source:session:entry` ids.

What was counted stays when a log is rewritten; only a call the log shows under another id is taken back.
"""

import json
import re
from pathlib import Path

from ..config import HOME
from ..db import insert_events, make_event, meta_json, meta_set, meta_set_json, upsert_sessions
from .utils import (
    LineScan,
    call_key,
    dedupe_paths,
    env_paths,
    insert_unless_elsewhere,
    is_dsbot_temp_dir,
    iso_ms,
    one_call,
    take_back_renamed,
)

PI_SESSIONS = HOME / ".pi/agent/sessions"
OMP_SESSIONS = HOME / ".omp/agent/sessions"
STEP_SESSIONS = HOME / ".stepcode/agent/sessions"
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


def _step_candidate_roots():
    return _candidate_roots_for(
        STEP_SESSIONS,
        ("STEP_CODING_AGENT_SESSION_DIR",),
        ("TALLY_STEP_DIR", "STEP_CODING_AGENT_DIR"),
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
    {
        "id": "step_code",
        "label": "Step Code",
        "paths_fn": _step_candidate_roots,
        "missing": "无本地会话日志",
        "missing_en": "No local session logs found",
        "meta_excluded_key": "step_code_excluded_dsbot",
        "checked": "code",
    },
]


def _session_id_from_path(path):
    m = SESSION_UUID_RE.search(Path(path).name)
    return m.group(1) if m else Path(path).stem


def _extract_usage(usage):
    """Return (input, cache_read, cache_write, cache_write_1h, output, reported_cost) or None."""
    if not isinstance(usage, dict):
        return None
    try:
        written = [usage.get(k) or 0 for k in ("input", "cacheRead", "cacheWrite", "cacheWrite1h", "output")]
        inp, cr, cw, cw1, out = map(int, written)
    except (TypeError, ValueError, OverflowError):  # this call is skipped, not the whole run
        return None
    if any(isinstance(v, float) and v != int(v) for v in written):
        return None

    reported_cost = None
    cost_obj = usage.get("cost")
    if isinstance(cost_obj, dict) and cost_obj.get("totalFromProvider") is True:
        try:
            total = float(cost_obj.get("total") or 0.0)
        except (TypeError, ValueError, OverflowError):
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


def _new_state(path):
    return {"offset": 0, "line": 0, "session": _session_id_from_path(path), "cwd": "", "title": "", "model": "",
            "provider": "", "excluded": False}


def _ingest_pi_tree(conn, root, source="pi", agent="Pi", titles=True):
    """Ingest a Pi-compatible tree-JSONL sessions directory incrementally; a rewritten file is read again."""
    if not root.exists():
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}

    meta_prefix = "%s_file_v2:" % source  # v2: every file is read once more, to take back calls counted twice
    excl_list_key = "%s_excluded_sessions_v1" % source
    excl_count_key = "%s_excluded_dsbot" % source
    id_prefix = "%s:" % source

    files, excluded_dirs = _discover_pi_files(root)

    pending = []
    again = set()  # sessions of rewritten files: whether they are test runs is judged anew
    for path in files:
        state = meta_json(conn, meta_prefix + str(path)) or _new_state(path)
        try:
            lines = LineScan(path, state)
            rewritten = lines.reset
            if rewritten:  # read it from the start; what it no longer holds stays counted
                again.add(state["session"])
                state = _new_state(path)
                lines = LineScan(path, state)
        except OSError:
            continue
        if lines.changed or rewritten:
            pending.append((path, state, lines))

    total_events = 0
    seen_sessions = set()
    excluded_sessions = set(meta_json(conn, excl_list_key) or []) - again

    for path, state, lines in pending:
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
        born = state.get("born") or 0  # when this file was forked off another: older entries are copies
        line_no = int(state.get("line") or 0)
        events = {}

        whole = not lines.offset  # read from its start: an id may have changed since it was counted
        unnamed = {}

        def key(logged_id, ms, parsed):
            timed = ms != fallback_ms
            if logged_id:
                return (one_call(conn, source, session, logged_id, ms) if timed
                        else "%s%s:%s" % (id_prefix, session, logged_id))
            if timed:  # not by its line: a rewrite moves lines
                return call_key(id_prefix + session, ms, (*parsed[:3], parsed[4]), unnamed)
            return "%s%s:line%d" % (id_prefix, session, idx)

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
                if obj.get("parentSession"):
                    born = iso_ms(obj.get("timestamp")) or 0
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
                    ts_ms = iso_ms(obj.get("timestamp")) or iso_ms(msg.get("timestamp")) or fallback_ms
                    dur_ms = msg.get("durationMs") if msg.get("durationMs") is not None else obj.get("durationMs")
                    ev = make_event(
                        key(obj.get("id") or msg.get("responseId"), ts_ms, parsed),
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
                    ts_ms = iso_ms(obj.get("timestamp")) or iso_ms(msg.get("timestamp")) or fallback_ms
                    dur_ms = msg.get("durationMs") if msg.get("durationMs") is not None else obj.get("durationMs")
                    ev = make_event(
                        key(obj.get("id"), ts_ms, parsed),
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
                ts_ms = iso_ms(obj.get("timestamp")) or fallback_ms
                kind = "compaction" if typ == "compaction" else "summary"
                ev = make_event(
                    key(obj.get("id"), ts_ms, parsed),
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

            if typ == "custom" and obj.get("customType") == "step-auto-clm-usage":
                # A context-upkeep call of Step Code: it belongs to the session but is no message.
                data = obj.get("data") or {}
                obj = {**obj, "type": "usage", "usage": data.get("usage"), "provider": data.get("provider"),
                       "model": data.get("model")}
                typ = "usage"

            if typ == "usage":
                parsed = _extract_usage(obj.get("usage"))
                if not parsed:
                    continue
                inp, cr, cw, cw1, out, rc = parsed
                ts_ms = iso_ms(obj.get("timestamp")) or fallback_ms
                ev = make_event(
                    key(obj.get("id"), ts_ms, parsed),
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
            if whole:
                take_back_renamed(conn, list(events.values()))
            insert_events(conn, [e for e in events.values() if e[9] >= born])
            insert_unless_elsewhere(conn, [e for e in events.values() if e[9] < born])
            if events or title or cwd:
                upsert_sessions(conn, [(source, session, title if titles else "", cwd)])
            if events:
                total_events += len(events)
                seen_sessions.add(session)

        meta_set_json(
            conn,
            meta_prefix + str(path),
            {
                **lines.mark,
                "line": line_no,
                "session": session,
                "cwd": cwd,
                "title": title,
                "model": cur_model,
                "provider": cur_provider,
                "excluded": excluded,
                "born": born,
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


def ingest_step(conn, sessions_root=None):
    """Ingest Step Code JSONL session logs incrementally."""
    root = _resolve_root_for(
        sessions_root,
        STEP_SESSIONS,
        ("STEP_CODING_AGENT_SESSION_DIR",),
        ("TALLY_STEP_DIR", "STEP_CODING_AGENT_DIR"),
    )
    return _ingest_pi_tree(conn, root, source="step_code", agent="Step Code")
