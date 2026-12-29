"""Factory Droid ingestor: ~/.factory/sessions/**/<uuid>.jsonl & <uuid>.settings.json.

Calls that make up the running total (settings.json) count one by one; where some are missing, the session is one row
with the total, on the day it began. See `utils.count_session`, also for the limit across two machines.
"""

import json
from pathlib import Path

from ..config import HOME
from ..db import make_event, meta_json, meta_set_json, upsert_sessions
from .utils import (
    call_key, count_session, dedupe_paths, env_paths, file_signature, is_dsbot_temp_dir, json_object, moment, name_of, one_record,
    text_of, timed, token_count,
)


def discover_roots(custom_roots=None):
    """Discover Factory Droid `sessions/` directories (~/.factory/sessions, FACTORY_HOME)."""
    if custom_roots is not None:
        raw = [custom_roots] if isinstance(custom_roots, (str, Path)) else list(custom_roots)
    else:
        raw = []
        for var in ("TALLY_DROID_DIRS", "FACTORY_HOME"):
            raw.extend(env_paths(var))
        raw.append(HOME / ".factory")
    out = []
    for item in dedupe_paths(raw):
        out.append(item if item.name == "sessions" else (item / "sessions"))
    return dedupe_paths(out)


SOURCE_META = [
    {
        "id": "droid",
        "label": "Factory Droid",
        "paths_fn": discover_roots,
        "missing": "无本地会话日志",
        "missing_en": "No local session logs found",
    }
]


def _extract_usage(obj):
    if not isinstance(obj, dict):
        return None
    inp = token_count(obj.get("inputTokens") or obj.get("input_tokens"))
    out_base = token_count(obj.get("outputTokens") or obj.get("output_tokens"))
    thinking = token_count(obj.get("thinking") or obj.get("thinkingTokens") or obj.get("reasoningTokens"))
    cw = token_count(obj.get("cacheCreation") or obj.get("cacheCreationInputTokens") or obj.get("cache_creation_input_tokens"))
    cr = token_count(obj.get("cacheRead") or obj.get("cacheReadInputTokens") or obj.get("cache_read_input_tokens"))
    out = out_base + thinking
    if not (inp or out or cw or cr):
        return None
    return inp, cr, cw, out


def ingest(conn, roots=None):
    """Ingest Factory Droid sessions from per-turn `.jsonl` usage or `.settings.json` totals."""
    active_roots = [r for r in discover_roots(custom_roots=roots) if r.is_dir()]
    if not active_roots:
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}

    # Group paired <uuid>.jsonl and <uuid>.settings.json by base path
    pairs = {}
    for root in active_roots:
        try:
            for p in sorted(root.rglob("*.settings.json")):
                if p.is_file():
                    stem = p.name[: -len(".settings.json")]
                    base = p.parent / stem
                    pairs.setdefault(str(base), {})["settings"] = p
            for p in sorted(root.rglob("*.jsonl")):
                if p.is_file():
                    base = p.with_suffix("")
                    pairs.setdefault(str(base), {})["jsonl"] = p
        except OSError:
            continue

    total_events = 0
    seen_sessions = set()
    for base_key, files in sorted(pairs.items()):
        settings_p = files.get("settings")
        jsonl_p = files.get("jsonl")
        sig = []
        try:
            if settings_p:
                sig.append(["s"] + file_signature(settings_p))
            if jsonl_p:
                sig.append(["j"] + file_signature(jsonl_p))
        except OSError:
            continue
        meta_key = "droid_sess_v2:" + base_key  # v2: calls, or one row with the total
        if meta_json(conn, meta_key) == sig:
            continue

        sid = Path(base_key).name
        title = ""
        cwd = ""
        model = ""
        created_ms = 0
        settings_usage = None

        if settings_p:
            try:
                sobj = json.loads(settings_p.read_text(encoding="utf-8", errors="ignore"))
            except (OSError, ValueError, RecursionError):
                sobj = None
            if isinstance(sobj, dict):
                model = text_of(sobj.get("model")).strip()
                with one_record(conn, "droid"):
                    settings_usage = _extract_usage(sobj.get("tokenUsage"))

        turn_events = []
        unnamed, seen = {}, {}
        if jsonl_p:
            try:
                fallback_ms = int(jsonl_p.stat().st_mtime * 1000)
                lines = jsonl_p.read_text(encoding="utf-8", errors="ignore").splitlines()
            except OSError:
                fallback_ms = 0
                lines = []
            for line in lines:
                if not line.strip():
                    continue
                obj = json_object(line)
                if obj is None:
                    continue
                typ = obj.get("type")
                if typ == "session_start":
                    sid = text_of(obj.get("id")) or sid
                    title = text_of(obj.get("title")).strip() or title
                    cwd = text_of(obj.get("cwd")).strip() or cwd
                    with one_record(conn, "droid"):
                        created_ms = moment(obj.get("created_at") or obj.get("timestamp")) or created_ms
                elif typ == "message":
                    msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
                    model = text_of(msg.get("model")).strip() or model
                    if msg.get("role") != "assistant":
                        continue
                    with one_record(conn, "droid"):
                        name_of(msg.get("model"))  # a call whose model is no name is not the model's before it
                        parsed = _extract_usage(msg.get("usage") or obj.get("usage"))
                        if not parsed:
                            continue
                        inp, cr, cw, out = parsed
                        logged = moment(obj.get("timestamp"))
                        ts_ms = logged or created_ms or fallback_ms
                        entry = name_of(obj.get("id"))
                        if entry:
                            ev_id = "droid:%s:%s" % (sid, entry)
                        else:
                            ev_id = call_key("droid:" + sid, logged, parsed, seen)
                            unnamed[ev_id] = logged
                        turn_events.append(timed(make_event(
                            ev_id, "droid", sid, "Factory Droid", "anthropic",
                            model or "unknown", "turn", ts_ms, inp, cr, cw, out,
                        )))

        if is_dsbot_temp_dir(cwd):
            meta_set_json(conn, meta_key, sig)
            continue

        def session_row(inp, cr, cw, out):
            try:
                ref_ms = int(settings_p.stat().st_mtime * 1000) if settings_p else 0
            except OSError:
                ref_ms = 0
            when = created_ms or ref_ms or (turn_events[0][9] if turn_events else 0)
            return make_event("droid:%s:session" % sid, "droid", sid, "Factory Droid", "anthropic",
                              model or "unknown", "session", when, inp, cr, cw, out)

        if turn_events or settings_usage:
            count_session(conn, "droid:" + sid, settings_usage, None, session_row, turn_events, unnamed)
            upsert_sessions(conn, [("droid", sid, title, cwd)])
            total_events += len(turn_events) or 1
            seen_sessions.add(sid)
        meta_set_json(conn, meta_key, sig)

    return {
        "files": len(pairs),
        "events": total_events,
        "sessions": len(seen_sessions),
        "excluded": 0,
    }
