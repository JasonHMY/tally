"""Qwen Code ingestor. Checked against the source of QwenLM/qwen-code (0.33).

Two records of the same calls:
- <runtime>/usage/token-usage-YYYY-MM.jsonl, a ledger with one line per model response (sub-agents, compression and
  naming included). It is on unless usage statistics are turned off.
- <runtime>/projects/<project>/chats/*.jsonl (early releases: tmp/<hash>/chats/<session>.jsonl), the conversations,
  which also know the project folder and the session's name.
The ledger is counted. A conversation's reply is counted only when no ledger line holds the same numbers at the same
time, so history from before the ledger or with statistics off is still there.
"""

import json
import re
from pathlib import Path

from ..config import HOME
from ..db import insert_events, make_event, meta_json, meta_set_json, upsert_sessions
from .utils import BAD_ROW, LineScan, dedupe_paths, env_paths, is_dsbot_temp_dir, iso_ms, number

# Auth types that speak the OpenAI protocol: thoughts are inside the candidates there.
_OPENAI = ("openai", "openai-responses", "qwen-oauth", "qwen-subscription")
_PROVIDERS = {"qwen-oauth": "qwen", "qwen-subscription": "qwen", "anthropic": "anthropic", "gemini": "google",
              "vertex-ai": "google"}
_SAME_CALL_MS = 300_000
_MODEL_DATE = re.compile(r"[-@](\d{4}-\d{2}-\d{2}|\d{8}|latest)$")


def discover_roots(custom_roots=None):
    """Qwen Code's runtime folders: QWEN_RUNTIME_DIR, QWEN_HOME, ~/.qwen."""
    if custom_roots is not None:
        return dedupe_paths([custom_roots] if isinstance(custom_roots, (str, Path)) else custom_roots)
    raw = []
    for var in ("TALLY_QWEN_DIR", "QWEN_RUNTIME_DIR", "QWEN_HOME", "QWEN_CODE_HOME"):
        raw.extend(env_paths(var))
    return dedupe_paths(raw + [HOME / ".qwen"])


SOURCE_META = [
    {
        "id": "qwen_code",
        "label": "Qwen Code",
        "paths_fn": discover_roots,
        "missing": "无本地会话日志",
        "missing_en": "No local session logs found",
        "checked": "code",
        "partly": "With Anthropic sign-in, cache writes are counted as input.",
    }
]


def _event(event_id, session, model, auth, ms, prompt, candidates, thoughts, cached, total, duration=None):
    prompt, candidates, thoughts, cached, total = (number(n) for n in (prompt, candidates, thoughts, cached, total))
    # Whether thoughts are inside the candidates or beside them shows in the total.
    output = total - prompt
    if not (total and candidates <= output <= candidates + thoughts):
        output = candidates if auth in _OPENAI else candidates + thoughts
    if cached <= prompt:
        prompt -= cached
    if not (ms and (prompt or cached or output)):
        return None
    return make_event(
        event_id, "qwen_code", session, "Qwen Code", _PROVIDERS.get(auth, "unknown"), str(model or "unknown"), "turn",
        ms, prompt, cached, 0, output, duration_ms=duration,
    )


def _ledger_event(row):
    if not (row.get("id") and row.get("sessionId")):
        return None
    return _event(
        "qwen_code:u:%s" % row["id"], str(row["sessionId"]), row.get("model"), row.get("authType"),
        iso_ms(row.get("timestamp")), row.get("inputTokens"), row.get("outputTokens"), row.get("thoughtsTokens"),
        row.get("cachedTokens"), row.get("totalTokens"), row.get("apiDurationMs"),
    )


def _chat_event(row, path):
    usage = row.get("usageMetadata")
    if row.get("type") != "assistant" or not isinstance(usage, dict):
        return None
    context = row.get("executionContext") or {}
    # A branch copies records under the same uuid and says where they came from.
    session = (row.get("forkedFrom") or {}).get("sessionId") or row.get("sessionId") or path.stem
    return _event(
        "qwen_code:c:%s" % (row.get("uuid") or "%s:%s" % (session, row.get("timestamp"))), str(session), row.get("model") or context.get("modelId"),
        context.get("authType"), iso_ms(row.get("timestamp")), usage.get("promptTokenCount"),
        usage.get("candidatesTokenCount"), usage.get("thoughtsTokenCount"), usage.get("cachedContentTokenCount"),
        usage.get("totalTokenCount"),
    )


def _answered(row):
    """(time, numbers, model that answered, sub-agent) of a response a conversation also records as telemetry."""
    event = (row.get("systemPayload") or {}).get("uiEvent") if row.get("subtype") == "ui_telemetry" else None
    if not isinstance(event, dict) or not str(event.get("event.name")).endswith("api_response"):
        return None
    numbers = tuple(event.get(k) for k in ("input_token_count", "output_token_count", "cached_content_token_count"))
    ms = iso_ms(event.get("event.timestamp") or row.get("timestamp"))
    return ms, numbers, str(event.get("model") or ""), str(event.get("subagent_name") or "")


def _chat_reply(row, path, answers):
    """(event or None, whether a sub-agent made it), under the model name the ledger has for this call."""
    event = _chat_event(row, path)
    sub = "subagents" in path.parts
    if event is None:
        return None, sub
    usage = row["usageMetadata"]
    numbers = tuple(usage.get(k) for k in ("promptTokenCount", "candidatesTokenCount", "cachedContentTokenCount"))
    near = [a for a in answers if a[1] == numbers and abs(a[0] - event[_TIME]) <= _SAME_CALL_MS]
    if near:
        best = min(near, key=lambda a: abs(a[0] - event[_TIME]))
        answers.remove(best)
        if best[2]:
            event = (*event[:_MODEL], best[2], *event[_MODEL + 1:])
        sub = sub or bool(best[3])
    return event, sub


def _same_model(a, b):
    """The same name but for the provider in front and a date or `-latest` behind: a server may answer with those."""
    a, b = (_MODEL_DATE.sub("", str(x).lower().rsplit("/", 1)[-1]) for x in (a, b))
    return a == b or "unknown" in (a, b)


def _new_lines(conn, path):
    """(rows added to a JSONL file since last time, what to save once they are stored)."""
    key = "qwen_code_lines_v1:" + str(path)
    lines = LineScan(path, meta_json(conn, key) or {"offset": 0})
    if not lines.changed:
        return (), None

    def rows():
        for raw in lines:
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if isinstance(row, dict):
                yield row

    return rows(), lambda: meta_set_json(conn, key, lines.mark)


def _chat_files(root):
    yield from root.glob("projects/*/chats/**/*.jsonl")
    yield from root.glob("projects/*/subagents/*/*.jsonl")
    # session-*.json(l) under tmp/ is the older Gemini-like form, read by gemini_cli.py.
    yield from (p for p in root.glob("tmp/*/chats/*.jsonl") if not p.name.startswith("session-"))


# Columns of a `make_event` row.
_ID, _SESSION, _MODEL, _TIME, _INPUT, _CACHED, _OUTPUT = 0, 2, 5, 9, 10, 11, 14


def _pair(conn, session, replies, subs):
    """Store the conversation replies of one session that the ledger does not hold.

    A ledger line stands for one reply; which one is remembered, so a later reply with the same numbers still counts.
    It is the same call only under the same model, and a sub-agent's line (`subs`) is never a reply of the main chat.
    """
    key = "qwen_code_pairs_v1:" + session
    pairs = meta_json(conn, key) or {}
    taken = set(pairs.values())

    def stored(prefix):
        return conn.execute(
            "SELECT id, time, input, cache_read, output, model FROM events WHERE source='qwen_code' AND session=? AND calls<>0"
            " AND id >= ? AND id < ? ORDER BY time, id",
            (session, prefix + ":", prefix + ";"),
        ).fetchall()

    ledger = [r for r in stored("qwen_code:u") if r[0] not in taken]
    waiting = {r[0]: ((r[1], r[2], r[3], r[4], r[5]), None) for r in stored("qwen_code:c")}
    for row in replies:
        waiting[row[_ID]] = ((row[_TIME], row[_INPUT], row[_CACHED], row[_OUTPUT], row[_MODEL]), row)

    keep = []
    for event_id, ((ms, *tokens, model), row) in sorted(waiting.items(), key=lambda item: (item[1][0][0], item[0])):
        if event_id in pairs:
            continue
        match = min(
            (r for r in ledger if [r[2], r[3], r[4]] == tokens and abs(r[1] - ms) <= _SAME_CALL_MS
             and _same_model(r[5], model) and (r[0] not in subs or event_id in subs)),
            key=lambda r: abs(r[1] - ms),
            default=None,
        )
        if match is None:
            if row is not None:
                keep.append(row)
            continue
        ledger.remove(match)
        pairs[event_id] = match[0]
        conn.execute("DELETE FROM events WHERE id=?", (event_id,))
    insert_events(conn, keep)
    if pairs:
        meta_set_json(conn, key, pairs)


def ingest(conn, roots=None):
    """Ingest Qwen Code's usage ledger and conversations."""
    totals = {"files": 0, "events": 0, "sessions": 0, "excluded": 0}
    replies, names, done = {}, {}, []
    excluded = set(meta_json(conn, "qwen_code_excluded_v1") or ())
    subs = set(meta_json(conn, "qwen_code_subagents_v1") or ())  # ids of rows a sub-agent made
    touched = set()
    for root in discover_roots(roots):
        for path in sorted(root.glob("usage/token-usage-*.jsonl")):
            totals["files"] += 1
            try:
                rows, save = _new_lines(conn, path)
                events = []
                for row in rows:
                    try:
                        event = _ledger_event(row)
                    except BAD_ROW:
                        continue
                    if event:
                        events.append(event)
                        if row.get("source") not in (None, "", "main"):
                            subs.add(event[_ID])
            except OSError:
                continue
            insert_events(conn, events)
            touched.update(e[_SESSION] for e in events)
            totals["events"] += len(events)
            if save:
                done.append(save)
        for path in sorted(_chat_files(root)):
            totals["files"] += 1
            try:
                rows, save = _new_lines(conn, path)
                answers = []
                for row in rows:
                    try:
                        session = str(
                            (row.get("forkedFrom") or {}).get("sessionId") or row.get("sessionId") or path.stem)
                        cwd = str(row.get("cwd") or "")
                        if is_dsbot_temp_dir(cwd):
                            excluded.add(session)
                        name = names.setdefault(session, ["", ""])
                        name[1] = name[1] or cwd
                        if row.get("subtype") == "custom_title" and not row.get("forkedFrom"):
                            title = str((row.get("systemPayload") or {}).get("customTitle") or "")
                            # An archived branch is named after what it is shown as, which may be the first prompt.
                            name[0] = "" if re.search(r"\(Branch(?: \d+)?\)$", title) else title or name[0]
                        answer = _answered(row)
                        if answer:
                            answers.append(answer)
                        event, sub = _chat_reply(row, path, answers)
                        if event:
                            replies.setdefault(session, {})[event[_ID]] = event
                            touched.add(session)
                            if sub:
                                subs.add(event[_ID])
                    except BAD_ROW:
                        continue
            except OSError:
                continue
            if save:
                done.append(save)

    for session in sorted(touched - excluded):
        _pair(conn, session, replies.get(session, {}).values(), subs)
    for session in excluded:
        conn.execute("DELETE FROM events WHERE source='qwen_code' AND session=?", (session,))
        conn.execute("DELETE FROM sessions WHERE source='qwen_code' AND id=?", (session,))
    meta_set_json(conn, "qwen_code_excluded_v1", sorted(excluded))
    meta_set_json(conn, "qwen_code_subagents_v1", sorted(subs))
    upsert_sessions(conn, [("qwen_code", s, *names.get(s, ("", ""))) for s in (touched | set(names)) - excluded])
    for save in done:
        save()
    totals["sessions"] = len(touched - excluded)
    totals["excluded"] = len(excluded)
    return totals
