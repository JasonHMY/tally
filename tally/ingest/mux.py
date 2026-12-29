"""Mux (now Xum) by Coder: ~/.xum or ~/.mux, sessions/<workspace>/chat.jsonl and chat-archive.jsonl.

Format checked against its source (historyService, the analytics ETL, usageHelpers.ts; commit 07f3daa). An answer
carries the usage of its whole turn; input includes cached and newly cached tokens, output includes reasoning. Calls
outside the chat (naming, memory) are in headless-usage.jsonl. A forked workspace repeats messages under their ids.
"""

import os

from ..config import HOME
from ..db import insert_events, make_event, meta_json, meta_set_json, upsert_sessions
from .utils import count, dedupe_paths, env_paths, garbled, is_dsbot_temp_dir, iso_ms, json_object, open_log


def discover_roots(custom_roots=None):
    """Mux's home folders."""
    if custom_roots is not None:
        return dedupe_paths(custom_roots)
    raw = []
    for var in ("TALLY_MUX_DIR", "XUM_ROOT", "MUX_ROOT"):
        raw += env_paths(var)
    return dedupe_paths(raw + [HOME / ".xum", HOME / ".mux"])


SOURCE_META = [{
    "id": "mux", "label": "Mux", "paths_fn": discover_roots, "checked": "code",
    "missing": "无本地会话记录", "missing_en": "No local chat history found",
}]


def _dict(value):
    return value if isinstance(value, dict) else {}


def _row(ev_id, sid, spec, usage, provider_meta, ms, kind="turn", **extra):
    """One record of usage. `spec` is Mux's "provider:model"."""
    if not isinstance(usage, dict) or not spec or not ms:
        return None
    anthropic, openai = _dict(provider_meta.get("anthropic")), _dict(provider_meta.get("openai"))
    if garbled(usage, ("inputTokens", "outputTokens", "cachedInputTokens", "reasoningTokens")) or garbled(
            anthropic, ("cacheCreationInputTokens", "cacheCreation1hInputTokens")):
        return None
    total, output = count(usage.get("inputTokens")), count(usage.get("outputTokens"))
    read = count(usage.get("cachedInputTokens") or _dict(usage.get("inputTokenDetails")).get("cacheReadTokens"))
    write = count(anthropic.get("cacheCreationInputTokens")
                  or _dict(usage.get("inputTokenDetails")).get("cacheWriteTokens"))
    reasoning = count(usage.get("reasoningTokens") or openai.get("reasoningTokens"))
    fresh = total - read - write if total >= read + write else total  # old rows: Anthropic input without cache
    if output < reasoning:  # old rows: reasoning beside the output
        output += reasoning
    if not (fresh or read or write or output):
        return None
    provider, found, model = str(spec).partition(":")
    if not found:
        provider, model = "mux", provider
    return make_event(ev_id, "mux", sid, "Mux", provider, model, kind, ms, fresh, read, write, output,
                      cache_write_1h=count(anthropic.get("cacheCreation1hInputTokens")), **extra)


def _several_calls(meta):
    """Whether an answer's `usage`, the sum of all its steps, is known to hold more than one call: it says more went in
    than `contextUsage`, which is the last step's. After a compaction `contextUsage` is how small the chat became instead
    (compactionHandler.ts, commit 07f3daa), which says nothing of the calls.
    """
    last = count(_dict(meta.get("contextUsage")).get("inputTokens"))
    return not meta.get("compacted") and 0 < last < count(_dict(meta.get("usage")).get("inputTokens"))


def _message(entry, sid):
    meta = _dict(entry.get("metadata"))
    mid = entry.get("id")
    if entry.get("role") != "assistant" or not mid:
        return
    ms = count(meta.get("timestamp")) or iso_ms(entry.get("createdAt"))
    yield _row("mux:%s" % mid, sid, meta.get("model"), meta.get("usage"), _dict(meta.get("providerMetadata")), ms,
               "session" if _several_calls(meta) else "turn",
               duration_ms=meta.get("duration"), ttft_ms=meta.get("ttftMs"))
    for index, tool in enumerate(meta.get("toolModelUsages") or []):
        tool = _dict(tool)
        yield _row("mux:%s:tool:%d" % (mid, index), sid, tool.get("model"), tool.get("usage"),
                   _dict(tool.get("providerMetadata")), count(tool.get("timestamp")) or ms)


def _headless(entry, sid):
    ms = count(entry.get("timestamp"))
    usage = _dict(entry.get("usage"))
    ev_id = "mux:headless:%s:%s:%s:%s" % (ms, entry.get("model"), usage.get("inputTokens"), usage.get("outputTokens"))
    yield _row(ev_id, sid, entry.get("model"), usage, _dict(entry.get("providerMetadata")), ms)


def _workspaces(root):
    """id → (title, project folder), from config.json."""
    found = {}
    try:
        config = json_object((root / "config.json").read_bytes()) or {}
    except OSError:
        return found
    for pair in config.get("projects") or []:
        if isinstance(pair, list) and len(pair) == 2 and isinstance(pair[1], dict):
            for space in pair[1].get("workspaces") or []:
                if isinstance(space, dict) and space.get("id"):
                    found[str(space["id"])] = (str(space.get("title") or ""), str(pair[0]))
    return found


def _ingest_log(conn, path, sid, parse, project):
    key = "mux_file_v2:" + str(path)  # v2: every log is read once more, for the kind
    state, lines = open_log(path, meta_json(conn, key), {})
    if not lines.changed or is_dsbot_temp_dir(project):
        return 0
    rows = {}
    for raw in lines:
        if b'"usage"' not in raw and b'"toolModelUsages"' not in raw:
            continue
        for row in parse(json_object(raw) or {}, sid):
            if row and not conn.execute("SELECT 1 FROM events WHERE id=? AND (session<>? OR output>?)",
                                        (row[0], sid, row[14])).fetchone():
                rows[row[0]] = row
    insert_events(conn, rows.values())
    meta_set_json(conn, key, dict(state, **lines.mark))
    return len(rows)


def ingest(conn, roots=None):
    files, events, sessions = 0, 0, set()
    for root in discover_roots(roots):
        spaces = _workspaces(root)
        try:
            names = sorted(os.listdir(root / "sessions"))
        except OSError:
            continue
        for sid in names:
            folder = root / "sessions" / sid
            title, project = spaces.get(sid, ("", ""))
            logs = [(folder / "chat-archive.jsonl", _message), (folder / "chat.jsonl", _message),
                    (folder / "headless-usage.jsonl", _headless)]
            # a finished subagent's logs are moved here when its own folder is cleared
            logs += [(p, _message) for p in sorted(folder.glob("subagent-transcripts/*/chat.jsonl"))]
            logs += [(p, _headless) for p in sorted(folder.glob("subagent-transcripts/*/headless-usage.jsonl"))]
            found = 0
            for path, parse in logs:
                if not path.is_file():
                    continue
                files += 1
                try:
                    found += _ingest_log(conn, path, sid, parse, project)
                except OSError:
                    continue
            events += found
            if found:
                sessions.add(sid)
            if found or conn.execute("SELECT 1 FROM sessions WHERE source='mux' AND id=?", (sid,)).fetchone():
                upsert_sessions(conn, [("mux", sid, title, project)])
    return {"files": files, "events": events, "sessions": len(sessions), "excluded": 0}
