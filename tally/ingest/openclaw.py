"""OpenClaw (incl. legacy Clawdbot / Moltbot) ingestor: ~/.openclaw/agents/*/sessions/*.jsonl, and what a reset or
deleted session leaves there (`.jsonl.reset.<time>`, `.jsonl.deleted.<time>`, either one `.zst`), by the names OpenClaw
itself counts usage in (src/config/sessions/transcript-file-names.ts, v2026.12.23). An archive is a copy, read after the
transcripts in use: it adds the calls nobody has counted, takes none back, and names only what has no name yet. A
compressed one that cannot be unpacked whole adds nothing and is tried again at the next run.

A forked session starts with copies of its parent's entries, so a call is known by its entry and time, not by its
session. Limit: an entry without an id or a time of its own keeps the session in its id, and counts again in a fork;
one with neither is known by its line, and a rewrite can put another call in its place. Until every machine runs this,
one that does not still sends the old `source:session:entry` ids.
"""

import json
import re
from pathlib import Path

from ..config import HOME
from ..db import amount, insert_events, insert_new_events, make_event, meta_json, meta_set_json, upsert_sessions
from .codex import _read_zst_lines
from .utils import (
    call_key,
    dedupe_paths,
    env_paths,
    file_signature,
    insert_unless_elsewhere,
    is_dsbot_temp_dir,
    json_object,
    moment,
    name_of,
    one_call,
    one_record,
    stated_total,
    take_back_renamed,
    text_of,
    timed,
    token_count,
)

# An id without the log's own name of an entry: by its time and numbers (`call_key`), or by its line.
_NAMELESS = re.compile(r":(?:\d+:\d+\.\d+\.\d+\.\d+(?:#\d+)?|line\d+)$")


def _named(key):
    return not _NAMELESS.search(key)


_ARCHIVE = re.compile(
    r"(.+)\.jsonl\.(?:reset|deleted)\.\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d(?:\.\d{3})?Z(?:\.[0-9a-f]{32})?(?:\.zst)?", re.ASCII)
# Run traces and compaction checkpoints are beside the transcripts, and their archives too: no usage is counted there.
_NOT_A_TRANSCRIPT = re.compile(
    r"\.(?:(?-i:trajectory)|checkpoint\.[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})$", re.I)


def session_of(name):
    """(session, whether it is an archive) for a file whose usage counts, else None."""
    archive = _ARCHIVE.fullmatch(name)
    stem = archive[1] if archive else name[:-6] if name.endswith(".jsonl") else None
    return None if stem is None or _NOT_A_TRANSCRIPT.search(stem) else (stem, bool(archive))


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
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(data, dict):
        return {}
    by_sid = {}
    for key, val in data.items():
        if not isinstance(val, dict):
            continue
        sid = text_of(val.get("sessionId") or val.get("id"))
        if not sid:
            continue
        title = text_of(val.get("label") or val.get("title") or val.get("displayName") or key).strip()
        cwd = text_of(val.get("cwd") or val.get("workspaceDir")).strip()
        model = text_of(val.get("model")).strip()
        by_sid[sid] = (title, cwd, model)
    return by_sid


def _extract_usage(usage):
    if not isinstance(usage, dict):
        return None
    raw_in = token_count(usage.get("input") or usage.get("inputTokens") or usage.get("input_tokens"))
    out = token_count(usage.get("output") or usage.get("outputTokens") or usage.get("output_tokens"))
    cr = token_count(usage.get("cacheRead") or usage.get("cacheReadTokens") or usage.get("cache_read_input_tokens"))
    cw = token_count(usage.get("cacheWrite") or usage.get("cacheWriteTokens") or usage.get("cache_creation_input_tokens"))
    cw1 = token_count(usage.get("cacheWrite1h"))
    total = stated_total(usage.get("totalTokens") or usage.get("total_tokens"))
    if (cr or cw) and total > 0 and (raw_in + out) == total:
        inp = max(0, raw_in - cr - cw)
    else:
        inp = raw_in

    cost = usage.get("cost")
    reported_cost = amount(cost.get("total") if isinstance(cost, dict) else cost) or None

    if not (inp or out or cr or cw or reported_cost is not None):
        return None
    return inp, cr, cw, cw1, out, reported_cost


def _take_back_beside(conn):
    """Once: up to 2.4.2 run traces and checkpoints were read as sessions, and a session so called is from one of them.
    What it counts is taken back. Returns those ids: one of them may be a call an archive has, and only an archive."""
    freed = meta_json(conn, "openclaw_beside_v1")
    if freed is None:
        rows = conn.execute("SELECT id, session FROM events WHERE source='openclaw' AND calls>0").fetchall()
        freed = [key for key, session in rows if _NOT_A_TRANSCRIPT.search(session)]
        conn.executemany("DELETE FROM events WHERE id=?", [(key,) for key in freed])
        meta_set_json(conn, "openclaw_beside_v1", freed)
    return set(freed)


def ingest(conn, roots=None):
    """Ingest OpenClaw session JSONL files incrementally by file signature."""
    freed = _take_back_beside(conn)
    sdirs = _candidate_session_dirs(discover_roots(custom_roots=roots))
    if not sdirs:
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}

    files = []
    seen_real = set()
    for sdir in sdirs:
        try:
            for jf in sorted(sdir.glob("*.jsonl*")):
                if not session_of(jf.name) or not jf.is_file():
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
    files.sort(key=lambda found: session_of(found[1].name)[1])  # every transcript in use before any archive

    index_cache = {}
    total_events = 0
    seen_sessions = set()
    for sdir, path in files:
        try:
            sig = file_signature(path)
        except OSError:
            continue
        meta_key = "openclaw_file_v3:" + str(path)  # v3: all is read again after `_take_back_beside`
        if meta_json(conn, meta_key) == sig:
            continue

        if sdir not in index_cache:
            index_cache[sdir] = _load_sessions_index(sdir)
        agent_name = sdir.parent.name if sdir.parent and sdir.parent.name not in ("", "agents") else ""

        sid, archived = session_of(path.name)
        idx_title, idx_cwd, idx_model = index_cache[sdir].get(sid, ("", "", ""))
        title = idx_title or (agent_name if agent_name else "")
        cwd = idx_cwd
        cur_model = idx_model
        cur_prov = "openclaw"
        try:
            fallback_ms = int(path.stat().st_mtime * 1000)
        except OSError:
            fallback_ms = 0

        try:  # a compressed file is unpacked whole before a line of it is acted on: a damaged one changes nothing
            if path.name.endswith(".zst"):
                lines = [raw.decode("utf-8", "ignore") for raw in _read_zst_lines(path)]
            else:
                lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except Exception:  # each decompressor raises errors of its own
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
            obj = json_object(line)
            if obj is None:
                continue
            typ = obj.get("type")
            if typ == "session":
                if text_of(obj.get("id")):
                    sid = text_of(obj["id"])
                    t2, c2, m2 = index_cache[sdir].get(sid, ("", "", ""))
                    title = t2 or title
                    cwd = c2 or cwd
                    cur_model = m2 or cur_model
                cwd = text_of(obj.get("cwd")).strip() or cwd
                continue
            if typ == "session_info":
                nm = text_of(obj.get("name")).strip()
                if nm:
                    title = nm
                continue
            if typ == "model_change":
                cur_model = text_of(obj.get("modelId") or obj.get("model")).strip() or cur_model
                cur_prov = text_of(obj.get("provider")).strip() or cur_prov
                continue
            if typ == "message":
                msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
                if msg.get("role") != "assistant":
                    continue
                cur_model = text_of(msg.get("model")).strip() or cur_model
                cur_prov = text_of(msg.get("provider")).strip() or cur_prov
                with one_record(conn, "openclaw"):
                    name_of(msg.get("model")), name_of(msg.get("provider"))  # not the ones before it, then
                    parsed = _extract_usage(msg.get("usage") or obj.get("usage"))
                    if parsed is None:
                        continue
                    inp, cr, cw, cw1, out, rc = parsed
                    ts_ms = moment(obj.get("timestamp")) or moment(msg.get("timestamp"))
                    ev_id = call_id(sid, name_of(obj.get("id") or msg.get("id")), ts_ms, parsed, idx)
                    ts_ms = ts_ms or fallback_ms
                    events[ev_id] = timed(make_event(
                        ev_id, "openclaw", sid, "OpenClaw", cur_prov, cur_model or "unknown",
                        "turn", ts_ms, inp, cr, cw, out, cache_write_1h=cw1, reported_cost=rc,
                    ))
            elif typ in ("compaction", "branch_summary"):
                with one_record(conn, "openclaw"):
                    parsed = _extract_usage(obj.get("usage"))
                    if parsed is None:
                        continue
                    inp, cr, cw, cw1, out, rc = parsed
                    ts_ms = moment(obj.get("timestamp"))
                    kind = "compaction" if typ == "compaction" else "summary"
                    ev_id = call_id(sid, name_of(obj.get("id")), ts_ms, parsed, idx)
                    ts_ms = ts_ms or fallback_ms
                    events[ev_id] = timed(make_event(
                        ev_id, "openclaw", sid, "OpenClaw", cur_prov,
                        name_of(obj.get("model")).strip() or cur_model or "unknown",
                        kind, ts_ms, inp, cr, cw, out, cache_write_1h=cw1, reported_cost=rc,
                    ))

        if is_dsbot_temp_dir(cwd):
            meta_set_json(conn, meta_key, sig)
            continue

        if events:
            # one session may be spread over several files, and what a rewrite drops was still spent
            rows = list(events.values())
            if archived:
                insert_events(conn, [r for r in rows if r[0] in freed and not conn.execute(
                    "SELECT 1 FROM events WHERE id=? AND calls>0", (r[0],)).fetchone()])
                insert_new_events(conn, rows)
                # A session that was reset is in no index any more, and what it says of itself may be out of date.
                known = conn.execute("SELECT title, project FROM sessions WHERE source='openclaw' AND id=?",
                                     (sid,)).fetchone()
                if known:
                    title, cwd = "" if known[0] else title, "" if known[1] else cwd
            else:
                take_back_renamed(conn, rows, _named)
                insert_unless_elsewhere(conn, rows)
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
