"""Mistral Vibe CLI ingestor: ~/.vibe/logs/session/*/meta.json (v2 & v3 unified layouts).

Calls that make up the running total (meta.json) count one by one, the session's cost whole on the last; where some are
missing, the session is one row with the total and the cost, on the day it began. See `utils.count_session`, also for
the limit across two machines.
Limit: a single call that has no time of its own and is corrected in place counts again.
"""

import json
from pathlib import Path

from ..config import HOME
from ..db import amount, make_event, meta_json, meta_set_json, upsert_sessions
from .utils import (
    call_key, count_session, dedupe_paths, env_paths, file_signature, is_dsbot_temp_dir, json_object, moment, name_of, one_record,
    text_of, timed, token_count,
)


def discover_roots(custom_roots=None):
    """Discover Mistral Vibe `logs/session/` directories (~/.vibe/logs/session, VIBE_HOME)."""
    if custom_roots is not None:
        raw = [custom_roots] if isinstance(custom_roots, (str, Path)) else list(custom_roots)
    else:
        raw = []
        for var in ("TALLY_VIBE_DIRS", "VIBE_HOME"):
            raw.extend(env_paths(var))
        raw.append(HOME / ".vibe")
    out = []
    for item in dedupe_paths(raw):
        if item.name == "session":
            out.append(item)
        elif (item / "logs/session").is_dir():
            out.append(item / "logs/session")
        else:
            out.append(item / "logs/session")
    return dedupe_paths(out)


SOURCE_META = [
    {
        "id": "vibe",
        "label": "Mistral Vibe",
        "paths_fn": discover_roots,
        "missing": "无本地会话日志",
        "missing_en": "No local session logs found",
    }
]


def _extract_model(meta):
    cfg = meta.get("config") if isinstance(meta.get("config"), dict) else {}
    for candidate in (meta.get("model"), cfg.get("active_model"), cfg.get("model")):
        if isinstance(candidate, dict):
            candidate = candidate.get("name") or candidate.get("id") or candidate.get("alias")
        if isinstance(candidate, str) and text_of(candidate).strip():
            return candidate.strip()
    return "devstral"


def _extract_cwd(meta):
    env = meta.get("environment") if isinstance(meta.get("environment"), dict) else {}
    for candidate in (meta.get("working_directory"), meta.get("cwd"), env.get("working_directory"), env.get("cwd")):
        if isinstance(candidate, str) and text_of(candidate).strip():
            return candidate.strip()
    return ""


def ingest(conn, roots=None):
    """Ingest Mistral Vibe session logs (`messages.jsonl` per-turn or `meta.json` stats fallback)."""
    active_roots = [r for r in discover_roots(custom_roots=roots) if r.is_dir()]
    if not active_roots:
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}

    meta_files = []
    seen_real = set()
    for root in active_roots:
        try:
            for pattern in ("*/meta.json", "unified/*/meta.json"):
                for mf in sorted(root.glob(pattern)):
                    if not mf.is_file():
                        continue
                    try:
                        real = str(mf.resolve())
                    except OSError:
                        real = str(mf)
                    if real in seen_real:
                        continue
                    seen_real.add(real)
                    meta_files.append(mf)
        except OSError:
            continue

    total_events = 0
    seen_sessions = set()
    for mf in meta_files:
        sess_dir = mf.parent
        msg_file = sess_dir / "messages.jsonl"
        try:
            sig = file_signature(mf)
            if msg_file.is_file():
                sig.extend(file_signature(msg_file))
        except OSError:
            continue
        meta_key = "vibe_sess_v2:" + str(mf)  # v2: calls or one row, never by row number
        if meta_json(conn, meta_key) == sig:
            continue

        try:
            meta = json.loads(mf.read_text(encoding="utf-8", errors="ignore"))
        except (OSError, ValueError, RecursionError):
            continue
        if not isinstance(meta, dict):
            meta_set_json(conn, meta_key, sig)
            continue

        cwd = _extract_cwd(meta)
        if is_dsbot_temp_dir(cwd):
            meta_set_json(conn, meta_key, sig)
            continue

        sid = text_of(meta.get("session_id")) or text_of(meta.get("id")) or sess_dir.name
        title = text_of(meta.get("title") or meta.get("summary")).strip()
        model = _extract_model(meta)
        try:
            fallback_ms = int(mf.stat().st_mtime * 1000)
        except OSError:
            fallback_ms = 0
        ts_default = 0
        with one_record(conn, "vibe"):
            ts_default = moment(meta.get("start_time") or meta.get("end_time") or meta.get("created_at"))
        ts_default = ts_default or fallback_ms

        events = []
        unnamed, seen = {}, {}
        if msg_file.is_file():
            try:
                lines = msg_file.read_text(encoding="utf-8", errors="ignore").splitlines()
            except OSError:
                lines = []
            for line in lines:
                if not line.strip():
                    continue
                obj = json_object(line)
                if obj is None:
                    continue
                usage = obj.get("usage")
                if not isinstance(usage, dict):
                    continue
                with one_record(conn, "vibe"):
                    inp, out, cr = [token_count(n) for n in (
                        usage.get("prompt_tokens") or usage.get("input_tokens"),
                        usage.get("completion_tokens") or usage.get("output_tokens"),
                        usage.get("cached_tokens") or usage.get("cache_read_tokens"))]
                    if not (inp or out or cr):
                        continue
                    m_turn = name_of(obj.get("model")).strip() or model
                    logged = moment(obj.get("timestamp"))
                    numbers = (max(0, inp - cr) if (cr and inp >= cr) else inp, cr, 0, out)
                    ev_id = call_key("vibe:" + sid, logged, numbers, seen)
                    unnamed[ev_id] = logged
                    events.append(timed(make_event(
                        ev_id, "vibe", sid, "Mistral Vibe", "mistral", m_turn,
                        "turn", logged or ts_default, *numbers,
                    )))

        stats = meta.get("stats") if isinstance(meta.get("stats"), dict) else {}
        said = None  # a total with a bad number in it is no total
        with one_record(conn, "vibe"):
            said = [token_count(n) for n in (
                stats.get("session_prompt_tokens") or stats.get("prompt_tokens"),
                stats.get("session_completion_tokens") or stats.get("completion_tokens"),
                stats.get("session_cached_tokens") or stats.get("cache_read_tokens"))]
        inp, out, cr = said or (0, 0, 0)
        cost = None
        if said and stats.get("session_cost") is not None:  # it prices the whole session, `count_session` places it
            cost = amount(stats["session_cost"]) or None
        total = (max(0, inp - cr) if (cr and inp >= cr) else inp, cr, 0, out)
        if not any(total):
            total = (0, 0, 0, 0) if cost else None

        def session_row(*numbers):
            return make_event("vibe:%s:session" % sid, "vibe", sid, "Mistral Vibe", "mistral", model,
                              "session", ts_default, *numbers)

        if events or total:
            count_session(conn, "vibe:" + sid, total, cost, session_row, events, unnamed)
            upsert_sessions(conn, [("vibe", sid, title, cwd)])
            total_events += len(events) or 1
            seen_sessions.add(sid)
        meta_set_json(conn, meta_key, sig)

    return {
        "files": len(meta_files),
        "events": total_events,
        "sessions": len(seen_sessions),
        "excluded": 0,
    }
