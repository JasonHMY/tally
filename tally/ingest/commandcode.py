"""Command Code: ~/.commandcode/projects/<folder>/<session>.jsonl (session format 3, a tree of entries).

Format checked against the npm package command-code 1.100.3: a reply carries `usage` and `model`; inputTokens
includes what was cached. A fork copies entries into a new file, so an entry is known by its id and time. Replies
taken back with /rewind stay in the file and were billed, so they count.
"""

from ..config import HOME
from ..db import insert_events, make_event, meta_json, meta_set_json, upsert_sessions
from .utils import count, dedupe_paths, env_paths, garbled, is_dsbot_temp_dir, iso_ms, json_object, open_log

_SIDE_FILES = (".checkpoints.jsonl", ".prompts.jsonl")


def discover_roots(custom_roots=None):
    """Command Code's `projects` folders."""
    if custom_roots is not None:
        return dedupe_paths(custom_roots)
    return dedupe_paths(env_paths("TALLY_COMMANDCODE_DIR") + [HOME / ".commandcode/projects"])


SOURCE_META = [{
    "id": "commandcode", "label": "Command Code", "paths_fn": discover_roots, "checked": "code",
    "partly": "Only the replies of a conversation are noted with token counts; summarizing it is not.",
    "missing": "无本地会话日志", "missing_en": "No local session logs found",
}]


def _reply(entry, sid):
    usage, message = entry.get("usage"), entry.get("message")
    if not isinstance(usage, dict) or not isinstance(message, dict) or message.get("role") != "assistant":
        return None
    keys = ("inputTokens", "cacheReadTokens", "cacheWriteTokens", "outputTokens")
    if garbled(usage, keys + ("cacheWriteTokens1h",)):
        return None
    total, read, write, output = (count(usage.get(k)) for k in keys)
    ms = iso_ms(entry.get("timestamp"))
    model = str(entry.get("model") or "")
    if not ms or not model or not entry.get("id") or total < read + write or not (total or output):
        return None
    # costUsd is left alone: it is the program's own guess from a price list
    return make_event("commandcode:%s:%s" % (entry["id"], ms), "commandcode", sid, "Command Code", "commandcode",
                      model, "turn", ms, total - read - write, read, write, output,
                      cache_write_1h=count(usage.get("cacheWriteTokens1h")))


def _ingest_log(conn, path):
    key = "commandcode_file_v1:" + str(path)
    state, lines = open_log(path, meta_json(conn, key), {"cwd": "", "title": ""})
    if not lines.changed:
        return 0
    sid = path.stem
    rows = {}
    for raw in lines:
        entry = json_object(raw)
        if entry is None:
            continue
        kind = entry.get("type")
        if kind == "session":
            state["cwd"] = str(entry.get("cwd") or "")
        elif kind == "session_info":
            state["title"] = str(entry.get("name") or state["title"])
        elif kind == "message":
            row = _reply(entry, sid)
            if row and not conn.execute("SELECT 1 FROM events WHERE id=? AND session<>?", (row[0], sid)).fetchone():
                rows[row[0]] = row
    if not is_dsbot_temp_dir(state["cwd"]):
        insert_events(conn, rows.values())
        upsert_sessions(conn, [("commandcode", sid, state["title"], state["cwd"])])
    else:
        rows = {}
    meta_set_json(conn, key, dict(state, **lines.mark))
    return len(rows)


def ingest(conn, roots=None):
    files, events, sessions = 0, 0, 0
    for root in discover_roots(roots):
        for path in sorted(root.glob("*/*.jsonl")):
            if path.name.endswith(_SIDE_FILES):
                continue
            files += 1
            try:
                found = _ingest_log(conn, path)
            except OSError:
                continue
            events += found
            sessions += 1 if found else 0
    return {"files": files, "events": events, "sessions": sessions, "excluded": 0}
