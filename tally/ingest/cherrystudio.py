"""Cherry Studio: <userData>/Data/cherrystudio.sqlite, and the logs of its Claude agents under a home of their own.

Checked against the maker's source (CherryHQ/cherry-studio, 91142f89): src/main/data/db/schemas/aiUsageRecord.ts:70-76
(the columns) and src/main/ai/runtime/claudeCode/usage.ts:11-14 (input_tokens holds the cache, no_cache_tokens does
not). Claude agents' calls are taken from their logs, under the Claude message id that claude.py uses. The database repeats them, so its rows of those agents are left out, and
so is what other tools sent through Cherry's gateway: they keep their own logs.
"""

import sqlite3

from ..config import HOME
from ..db import insert_events, make_event, meta_json, meta_set_json, readonly_sqlite, upsert_sessions
from .claude import parse_claude_usage
from .logs import ODD, given_title, keep_larger, number, scan_logs, text
from .utils import dedupe_paths, env_paths, file_signature, xdg_config_home

# Agents whose calls are in no log that is read.
OWN_AGENTS = ("pi-durable", "local")
# Named one by one: the table also has columns about the user's keys.
COLUMNS = ("id, request_id, message_kind, message_id, provider_id, model_id, source_type, source_id, input_tokens, "
           "output_tokens, no_cache_tokens, cache_read_tokens, cache_write_tokens, cost, cost_currency, cost_source, "
           "time_first_token_ms, time_completion_ms, created_at")


def _roots():
    bases = [HOME / "Library/Application Support", xdg_config_home(HOME)] + env_paths("APPDATA")
    return dedupe_paths(env_paths("TALLY_CHERRYSTUDIO_DIR") + [base / "CherryStudio" for base in bases])


SOURCE_META = [{
    "id": "cherrystudio",
    "label": "Cherry Studio",
    "paths_fn": _roots,
    "missing": "无本地数据库",
    "missing_en": "No local database found",
    "checked": "code",
    "partly": "Chats of version 1, and totals carried over from it, have no single calls and are not counted.",
}]


def _rows(src, table, columns):
    try:
        return {r[0]: tuple(r)[1:] for r in src.execute("SELECT id, %s FROM %s" % (columns, table))}
    except sqlite3.OperationalError:
        return {}


def _parent(src, table, column, ident):
    """The one a message belongs to, asked one at a time: there are many messages."""
    try:
        row = src.execute("SELECT %s FROM %s WHERE id=?" % (column, table), (ident,)).fetchone()
    except sqlite3.OperationalError:
        return ""
    return text(row[0]) if row else ""


def _calls(src):
    """(events, sessions) of the usage table."""
    agents = _rows(src, "agent", "type")
    runs = _rows(src, "agent_session", "agent_id, name, is_name_manually_edited, workspace_id")
    folders = _rows(src, "agent_workspace", "path")
    topics = _rows(src, "topic", "name, is_name_manually_edited")
    events, sessions = [], {}
    for row in src.execute("SELECT %s FROM ai_usage_record WHERE record_kind='invocation'" % COLUMNS):
        row = dict(row)
        request, kind, source = text(row.get("request_id")), row.get("message_kind"), row.get("source_type")
        if request.startswith("claude-agent:") or (kind is None and source is None):
            continue
        title = folder = ""
        if kind == "agent-session" or source == "agent":
            session = _parent(src, "agent_session_message", "session_id", row.get("message_id"))
            run = runs.get(session)
            agent = run[0] if run else row.get("source_id")
            if agents.get(agent, ("",))[0] not in OWN_AGENTS:
                continue
            if run:
                title = given_title(run[1]) if run[2] else ""
                folder = text(folders.get(run[3], ("",))[0])
        else:
            session = _parent(src, "message", "topic_id", row.get("message_id"))
            topic = topics.get(session)
            title = given_title(topic[0]) if topic and topic[1] else ""  # an automatic name can be the first message
        session = session or "app:%s" % (row.get("source_id") or source or "chat")
        try:
            read, write = number(row.get("cache_read_tokens")), number(row.get("cache_write_tokens"))
            # input_tokens holds the cache, output_tokens the reasoning.
            inp = (number(row["no_cache_tokens"]) if row.get("no_cache_tokens") is not None
                   else max(0, number(row.get("input_tokens")) - read - write))
            out = number(row.get("output_tokens"))
            ms = number(row.get("created_at"))
        except ODD:
            continue
        if not (inp or read or write or out) or not ms:
            continue
        cost = row.get("cost") if row.get("cost_source") == "provider" and row.get("cost_currency") == "USD" else None
        events.append(make_event(
            "cherrystudio-sqlite:%s" % row["id"], "cherrystudio", session, "Cherry Studio",
            text(row.get("provider_id"))[:40] or "unknown", text(row.get("model_id")).split("::")[-1] or "unknown",
            "turn", ms, inp, read, write, out, reported_cost=cost,
            duration_ms=row.get("time_completion_ms"), ttft_ms=row.get("time_first_token_ms")))
        sessions[session] = ("cherrystudio", session, title, folder)
    return events, list(sessions.values())


def _database(conn, path):
    key = "cherrystudio_db_v1:%s" % path
    try:
        signature = file_signature(path)
        if meta_json(conn, key) == signature:
            return 0
        src = readonly_sqlite(path)
        try:
            events, sessions = _calls(src)
        finally:
            src.close()
    except (OSError, sqlite3.Error):
        return 0
    insert_events(conn, events)
    upsert_sessions(conn, [s for s in sessions if s[2] or s[3]])
    meta_set_json(conn, key, signature)
    return len(events)


def _log_line(obj, path, state, found, sessions):
    session = text(obj.get("sessionId")) or path.stem
    try:
        event = parse_claude_usage(obj, session, int(path.stat().st_mtime * 1000))
    except (TypeError, ValueError, AttributeError, OverflowError):
        return
    if event:
        # The same id as claude.py's, so a call that both can see is one call.
        keep_larger(found, (event[0], "cherrystudio", event[2], "Cherry Studio", *event[4:]))
        cwd = text(obj.get("cwd"))
        if cwd:
            sessions.setdefault(session, {})["project"] = cwd


def ingest(conn, roots=None):
    roots = _roots() if roots is None else roots
    databases = [p for p in (root / "Data/cherrystudio.sqlite" for root in roots) if p.is_file()]
    events = sum(_database(conn, path) for path in databases)
    logs = [p for root in roots for folder in ("Data/Agents/.claude/projects", ".claude/projects")
            for p in sorted((root / folder).rglob("*.jsonl"))]
    result = scan_logs(conn, "cherrystudio", logs, _log_line, wanted=(b'"usage"',))
    return {**result, "files": result["files"] + len(databases), "events": result["events"] + events}
