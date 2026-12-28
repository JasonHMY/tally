"""OpenClaw (incl. legacy Clawdbot / Moltbot) ingestor: ~/.openclaw/agents/*/sessions/*.jsonl.

A forked session starts with copies of its parent's entries, so a call is known by its entry and time, not by its
session. Limit: an entry without an id or a time of its own keeps the session in its id, and counts again in a fork;
one with neither is known by its line, and a rewrite can put another call in its place. Until every machine runs this,
one that does not still sends the old `source:session:entry` ids.
"""

import json
from pathlib import Path

from ..config import HOME
from ..db import make_event, meta_json, meta_set_json, upsert_sessions
from .utils import (
    call_key,
    dedupe_paths,
    env_paths,
    file_signature,
    insert_unless_elsewhere,
    is_dsbot_temp_dir,
    iso_ms,
    one_call,
    take_back_renamed,
)


def discover_roots(custom_roots=None):
    """Discover OpenClaw agent root directories (~/.openclaw, ~/.clawdbot, ~/.moltbot)."""
    if custom_roots is not None:
        raw = [custom_roots] if isinstance(custom_roots, (str, Path)) else list(custom_roots)
        return dedupe_paths(raw)
    raw = []
    for var in ("TALLY_OPENCLAW_DIRS", "OPENCLAW_STATE_DIR", "OPENCLAW_HOME"):
        raw.extend(env_paths(var))
    raw.extend([HOME / ".openclaw", HOME / ".clawdbot", HOME / ".moltbot"])
    return dedupe_paths(raw)


def _candidate_session_dirs(roots):
    dirs = []
    for root in roots:
        if not root.is_dir():
            continue
        if root.name == "sessions":
            dirs.append(root)
            continue
        agents_dir = root if root.name == "agents" else (root / "agents")
        if agents_dir.is_dir():
            try:
                for agent_dir in sorted(agents_dir.iterdir()):
                    sdir = agent_dir / "sessions"
                    if sdir.is_dir():
                        dirs.append(sdir)
            except OSError:
                pass
    return dedupe_paths(dirs)


SOURCE_META = [
    {
        "id": "openclaw",
        "label": "OpenClaw",
        "paths_fn": lambda: _candidate_session_dirs(discover_roots()) or [HOME / ".openclaw/agents"],
        "missing": "无本地会话日志",
        "missing_en": "No local session logs found",
    }
]


def _load_sessions_index(sessions_dir):
    idx_file = sessions_dir / "sessions.json"
    if not idx_file.is_file():
        return {}
    try:
        data = json.loads(idx_file.read_text(encoding="utf-8", errors="ignore"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    by_sid = {}
    for key, val in data.items():
        if not isinstance(val, dict):
            continue
        sid = str(val.get("sessionId") or val.get("id") or "")
        if not sid:
            continue
        title = str(val.get("label") or val.get("title") or val.get("displayName") or key or "").strip()
        cwd = str(val.get("cwd") or val.get("workspaceDir") or "").strip()
        model = str(val.get("model") or "").strip()
        by_sid[sid] = (title, cwd, model)
    return by_sid


def _extract_usage(usage):
    if not isinstance(usage, dict):
        return None
    raw_in = max(0, int(usage.get("input") or usage.get("inputTokens") or usage.get("input_tokens") or 0))
    out = max(0, int(usage.get("output") or usage.get("outputTokens") or usage.get("output_tokens") or 0))
    cr = max(0, int(usage.get("cacheRead") or usage.get("cacheReadTokens") or usage.get("cache_read_input_tokens") or 0))
    cw = max(0, int(usage.get("cacheWrite") or usage.get("cacheWriteTokens") or usage.get("cache_creation_input_tokens") or 0))
    cw1 = max(0, int(usage.get("cacheWrite1h") or 0))
    total = max(0, int(usage.get("totalTokens") or usage.get("total_tokens") or 0))
    if (cr or cw) and total > 0 and (raw_in + out) == total:
        inp = max(0, raw_in - cr - cw)
    else:
        inp = raw_in

    reported_cost = None
    cost_obj = usage.get("cost")
    if isinstance(cost_obj, dict) and cost_obj.get("total") is not None:
        try:
            cv = float(cost_obj["total"])
            if cv > 0:
                reported_cost = cv
        except (TypeError, ValueError):
            pass
    elif isinstance(cost_obj, (int, float)) and cost_obj > 0:
        reported_cost = float(cost_obj)

    if not (inp or out or cr or cw or reported_cost is not None):
        return None
    return inp, cr, cw, cw1, out, reported_cost


def ingest(conn, roots=None):
    """Ingest OpenClaw session JSONL files incrementally by file signature."""
    sdirs = _candidate_session_dirs(discover_roots(custom_roots=roots))
    if not sdirs:
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}

    files = []
    seen_real = set()
    for sdir in sdirs:
        try:
            for jf in sorted(sdir.glob("*.jsonl")):
                if not jf.is_file():
                    continue
                try:
                    real = str(jf.resolve())
                except OSError:
                    real = str(jf)
                if real in seen_real:
                    continue
                seen_real.add(real)
                files.append((sdir, jf))
        except OSError:
            continue

    index_cache = {}
    total_events = 0
    seen_sessions = set()
    for sdir, path in files:
        try:
            sig = file_signature(path)
        except OSError:
            continue
        meta_key = "openclaw_file_v2:" + str(path)  # v2: every file of a session, a forked call once
        if meta_json(conn, meta_key) == sig:
            continue

        if sdir not in index_cache:
            index_cache[sdir] = _load_sessions_index(sdir)
        agent_name = sdir.parent.name if sdir.parent and sdir.parent.name not in ("", "agents") else ""

        sid = path.stem
        idx_title, idx_cwd, idx_model = index_cache[sdir].get(sid, ("", "", ""))
        title = idx_title or (agent_name if agent_name else "")
        cwd = idx_cwd
        cur_model = idx_model
        cur_prov = "openclaw"
        try:
            fallback_ms = int(path.stat().st_mtime * 1000)
        except OSError:
            fallback_ms = 0

        try:
            lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue

        unnamed = {}

        def call_id(session, logged_id, ms, parsed, idx):
            if logged_id:
                return (one_call(conn, "openclaw", session, logged_id, ms) if ms
                        else "openclaw:%s:%s" % (session, logged_id))
            if ms:  # not by its line: a rewrite moves lines
                return call_key("openclaw:" + session, ms, (*parsed[:3], parsed[4]), unnamed)
            return "openclaw:%s:line%d" % (session, idx)

        events = {}
        for idx, line in enumerate(lines):
            if not line.strip():
                continue
            if '"usage"' not in line and '"session"' not in line and '"model_change"' not in line and '"session_info"' not in line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            typ = obj.get("type")
            if typ == "session":
                if obj.get("id"):
                    sid = str(obj["id"])
                    t2, c2, m2 = index_cache[sdir].get(sid, ("", "", ""))
                    title = t2 or title
                    cwd = c2 or cwd
                    cur_model = m2 or cur_model
                if obj.get("cwd"):
                    cwd = str(obj["cwd"]).strip()
                continue
            if typ == "session_info":
                nm = str(obj.get("name") or "").strip()
                if nm:
                    title = nm
                continue
            if typ == "model_change":
                if obj.get("modelId") or obj.get("model"):
                    cur_model = str(obj.get("modelId") or obj.get("model")).strip()
                if obj.get("provider"):
                    cur_prov = str(obj["provider"]).strip()
                continue
            if typ == "message":
                msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
                if msg.get("role") != "assistant":
                    continue
                if msg.get("model"):
                    cur_model = str(msg["model"]).strip() or cur_model
                if msg.get("provider"):
                    cur_prov = str(msg["provider"]).strip() or cur_prov
                parsed = _extract_usage(msg.get("usage") or obj.get("usage"))
                if parsed is None:
                    continue
                inp, cr, cw, cw1, out, rc = parsed
                ts_ms = iso_ms(obj.get("timestamp")) or iso_ms(msg.get("timestamp"))
                ev_id = call_id(sid, obj.get("id") or msg.get("id"), ts_ms, parsed, idx)
                ts_ms = ts_ms or fallback_ms
                events[ev_id] = make_event(
                    ev_id, "openclaw", sid, "OpenClaw", cur_prov, cur_model or "unknown",
                    "turn", ts_ms, inp, cr, cw, out, cache_write_1h=cw1, reported_cost=rc,
                )
            elif typ in ("compaction", "branch_summary"):
                parsed = _extract_usage(obj.get("usage"))
                if parsed is None:
                    continue
                inp, cr, cw, cw1, out, rc = parsed
                ts_ms = iso_ms(obj.get("timestamp"))
                kind = "compaction" if typ == "compaction" else "summary"
                ev_id = call_id(sid, obj.get("id"), ts_ms, parsed, idx)
                ts_ms = ts_ms or fallback_ms
                events[ev_id] = make_event(
                    ev_id, "openclaw", sid, "OpenClaw", cur_prov,
                    str(obj.get("model") or cur_model or "unknown").strip(),
                    kind, ts_ms, inp, cr, cw, out, cache_write_1h=cw1, reported_cost=rc,
                )

        if is_dsbot_temp_dir(cwd):
            meta_set_json(conn, meta_key, sig)
            continue

        if events:
            # one session may be spread over several files, and what a rewrite drops was still spent
            take_back_renamed(conn, list(events.values()))
            insert_unless_elsewhere(conn, events.values())
            upsert_sessions(conn, [("openclaw", sid, title, cwd)])
            total_events += len(events)
            seen_sessions.add(sid)
        meta_set_json(conn, meta_key, sig)

    return {
        "files": len(files),
        "events": total_events,
        "sessions": len(seen_sessions),
        "excluded": 0,
    }
