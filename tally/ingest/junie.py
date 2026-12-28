"""JetBrains Junie: ~/.junie/sessions/<id>/events.jsonl, one `LlmResponseMetadataEvent` per model answer.

Format checked against @jetbrains/junie 3110.7.0 (release junie.jar; class line numbers): the four counts of a
`modelUsage` stand beside each other. Input holds no cache, and output holds the reasoning, whoever the provider is:
AnthropicChatRequest.kt:235, OpenAIChatRequest.kt:87 (prompt less cached), OpenAIResponsesRequest.kt:97 (input less
cached and cache write), GoogleLlmRequest.kt:204 (output is candidates plus thoughts). LlmMetadata.kt:24 writes them.
A fork is a copy of the file, so a call is known by its time and numbers, not by its session.
"""

from ..config import HOME
from ..db import insert_events, make_event, meta_json, meta_set_json, upsert_sessions
from .utils import count, dedupe_paths, env_paths, garbled, is_dsbot_temp_dir, json_object, open_log


def discover_roots(custom_roots=None):
    """Junie's home folders."""
    if custom_roots is not None:
        return dedupe_paths(custom_roots)
    return dedupe_paths(env_paths("TALLY_JUNIE_DIR") + env_paths("JUNIE_HOME") + [HOME / ".junie"])


SOURCE_META = [{
    "id": "junie", "label": "Junie", "paths_fn": discover_roots, "checked": "code",
    "missing": "无本地会话日志", "missing_en": "No local session logs found",
}]


def _folders(sessions):
    """Project folder of each session, from the index Junie keeps beside them."""
    found = {}
    try:
        with open(sessions / "index.jsonl", "rb") as handle:
            for raw in handle:
                entry = json_object(raw)
                if entry and entry.get("sessionId") and entry.get("projectDir"):
                    found[str(entry["sessionId"])] = str(entry["projectDir"])
    except OSError:
        pass
    return found


def _calls(entry, sid):
    event = entry.get("event")
    agent = event.get("agentEvent") if isinstance(event, dict) else None
    if not isinstance(agent, dict) or agent.get("kind") != "LlmResponseMetadataEvent":
        return
    ms = count(entry.get("timestampMs"))
    for index, usage in enumerate(agent.get("modelUsage") or []):
        if not isinstance(usage, dict) or not usage.get("model") or not ms:
            continue
        keys = ("inputTokens", "cacheInputTokens", "cacheCreateTokens", "outputTokens")
        tokens = [count(usage.get(k)) for k in keys]
        if garbled(usage, keys) or not any(tokens):
            continue
        cost = usage.get("cost")
        ev_id = "junie:%s:%s:%s:%s" % (ms, usage["model"], ":".join(map(str, tokens)), index)
        yield make_event(ev_id, "junie", sid, "Junie", "junie", str(usage["model"]), "turn", ms, *tokens,
                         reported_cost=cost if type(cost) in (int, float) and cost > 0 else None,
                         duration_ms=usage.get("time"))


def ingest(conn, roots=None):
    files, events, sessions = 0, 0, set()
    for root in discover_roots(roots):
        folders = _folders(root / "sessions")
        for path in sorted(root.glob("sessions/*/events.jsonl")):
            files += 1
            sid = path.parent.name
            project = folders.get(sid, "")
            if is_dsbot_temp_dir(project):
                continue
            key = "junie_file_v1:" + str(path)
            try:
                state, lines = open_log(path, meta_json(conn, key), {})
                if not lines.changed:
                    continue
                rows = {}
                for raw in lines:
                    if b"LlmResponseMetadataEvent" in raw:
                        for row in _calls(json_object(raw) or {}, sid):
                            # a fork repeats the line: the session that was read first keeps the call
                            if not conn.execute("SELECT 1 FROM events WHERE id=?", (row[0],)).fetchone():
                                rows[row[0]] = row
            except OSError:
                continue
            insert_events(conn, rows.values())
            if rows or project:
                upsert_sessions(conn, [("junie", sid, "", project)])
            events += len(rows)
            sessions.update([sid] if rows else [])
            meta_set_json(conn, key, dict(state, **lines.mark))
    return {"files": files, "events": events, "sessions": len(sessions), "excluded": 0}
