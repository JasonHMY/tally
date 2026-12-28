"""GitHub Copilot CLI and the Copilot desktop app, which run the same runtime and write the same logs:
~/.copilot/session-state/<session-id>/events.jsonl. (The app's data.db only repeats lifetime sums.)

Format checked against the event schema and code inside @github/copilot 1.0.40, 1.0.60 and 1.0.129.
`session.usage_record` (new versions) is one call, with an identity that stays the same in copies. Older versions only
write `session.shutdown`, the totals of one run of the program: every resume starts them from zero again.

Nothing is dropped because a log is seen for the first time (a copy, a move, a log that was cut down): a row is taken
back only when what replaces it is read. Limits: the total of a session's first run is kept under the id 2.4.2 used
(copilot:<session>:shutdown:<model>), later runs get their own. 2.4.2 kept the last run's total under that id, so where
two machines hold a resumed session and only one of them is updated, the hub can count its last run twice. A log
rewritten to lose an earlier run's total leaves that run's row behind. A call with neither an id nor an interactionId
is known by its line, as 2.4.2 knew it: a rewrite that moves the line counts it again.
"""

from pathlib import Path

from ..config import HOME, canonical_model
from ..db import insert_events, make_event, meta_json, meta_set_json, upsert_sessions
from .utils import (beyond, count, dedupe_paths, env_paths, file_signature, garbled, is_dsbot_temp_dir, iso_ms,
                    json_object, open_log)


def discover_roots(custom_roots=None):
    """Discover `session-state/` directories (~/.copilot/session-state, COPILOT_HOME)."""
    if custom_roots is not None:
        raw = [custom_roots] if isinstance(custom_roots, (str, Path)) else list(custom_roots)
    else:
        raw = []
        for var in ("TALLY_COPILOT_DIRS", "COPILOT_HOME"):
            raw.extend(env_paths(var))
        raw.append(HOME / ".copilot")
    out = []
    for item in dedupe_paths(raw):
        out.append(item if item.name == "session-state" else (item / "session-state"))
    return dedupe_paths(out)


SOURCE_META = [
    {
        "id": "copilot",
        "label": "Copilot CLI",
        "paths_fn": discover_roots,
        "checked": "code",
        "partly": "Older versions only note totals when the program ends: a run that was killed is missing, and the "
                  "totals count on the day it ended.",
        "missing": "无本地会话日志",
        "missing_en": "No local session logs found",
    }
]


def _read_workspace_yaml(sess_dir):
    """(title, folder) from workspace.yaml. A name the user did not give is the first message, so it is not a title."""
    wf = sess_dir / "workspace.yaml"
    values = {}
    try:
        for line in wf.read_text(encoding="utf-8", errors="ignore").splitlines():
            key, found, value = line.partition(":")
            if found and not key.startswith((" ", "#")):
                values[key.strip()] = value.strip().strip('"').strip("'").strip()
    except OSError:
        pass
    title = values.get("name", "") if values.get("user_named") == "true" else ""
    return title, values.get("cwd", "")


# The names each count goes by: today's first, then those of older logs, which 2.4.2 read too
_FIELDS = (("inputTokens", "input_tokens", "promptTokens"),
           ("cacheReadTokens", "cache_read_input_tokens", "cachedTokens"),
           ("cacheWriteTokens", "cache_creation_input_tokens"),
           ("outputTokens", "output_tokens", "completionTokens"))


def _tokens(usage):
    """(input, cache_read, cache_write, output). The input Copilot names includes what was cached."""
    if not isinstance(usage, dict) or garbled(usage, [name for names in _FIELDS for name in names]):
        return None
    total, read, write, output = (next((count(usage[n]) for n in names if usage.get(n)), 0) for names in _FIELDS)
    fresh = total - read - write if total >= read + write else total
    return (fresh, read, write, output) if total or read or write or output else None


def _event(ev_id, sid, model, kind, ms, tokens, provider="openai", **extra):
    return make_event(ev_id, "copilot", sid, "Copilot CLI", provider or "openai", model or "unknown", kind, ms,
                      *tokens, **extra)


def _ingest_log(conn, path):
    key = "copilot_file_v2:" + str(path)
    sid = path.parent.name
    state, lines = open_log(path, meta_json(conn, key),
                            {"model": "", "cwd": "", "totals": {}, "calls": False, "open": {}, "first": {}, "line": 0})
    title, cwd = _read_workspace_yaml(path.parent)
    events = {}
    fallback = int(path.stat().st_mtime * 1000)
    for raw in lines:
        number = state.get("line", 0)  # as 2.4.2 numbered them: str.splitlines(), which breaks at more than "\n"
        state["line"] = number + len(raw.decode("utf-8", "ignore").splitlines())
        obj = json_object(raw) if b'"session.' in raw or b'"assistant.usage"' in raw else None
        if obj is None:
            continue
        etype = obj.get("type")
        data = obj.get("data") if isinstance(obj.get("data"), dict) else {}
        ms = iso_ms(obj.get("timestamp")) or fallback

        if etype == "session.start":
            ctx = data.get("context") if isinstance(data.get("context"), dict) else {}
            state["cwd"] = str(data.get("cwd") or ctx.get("cwd") or state["cwd"]).strip()
            state["model"] = str(data.get("selectedModel") or data.get("model") or state["model"]).strip()
        elif etype == "session.model_change":
            state["model"] = str(data.get("newModel") or data.get("model") or state["model"]).strip()
        elif etype == "session.resume":
            state["totals"], state["open"], state["calls"] = {}, {}, False  # a new run, maybe another version
        elif etype == "session.usage_record":
            usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
            tokens = _tokens(usage)
            identity = usage.get("accounting")
            if tokens is None or not isinstance(identity, dict) or not identity.get("usageId"):
                continue
            state["calls"] = True
            ev_id = "copilot:call:%s:%s:%s" % (
                identity.get("sourceSessionId"), identity.get("sequence"), identity["usageId"])
            # a copy (in a fork, a checkpoint or a parent agent) must not move the call
            if conn.execute("SELECT 1 FROM events WHERE id=? AND calls>0", (ev_id,)).fetchone():
                continue
            events.setdefault(ev_id, _event(
                ev_id, sid, str(usage.get("model") or state["model"]), "turn",
                iso_ms(obj.get("occurredAt")) or ms, tokens, usage.get("modelProvider"),
                fingerprint=usage.get("responseModel"), duration_ms=usage.get("duration"),
                ttft_ms=usage.get("timeToFirstTokenMs")))
        elif etype == "assistant.usage":
            usage = data.get("usage") if isinstance(data.get("usage"), dict) else data
            tokens = _tokens(usage)
            if tokens is None:
                continue
            ev_id = "copilot:%s:%s" % (sid, obj.get("id") or data.get("interactionId") or number)  # 2.4.2's ids
            if state["calls"]:  # this call has its record: a row an older Tally made of this line goes
                conn.execute("DELETE FROM events WHERE id=?", (ev_id,))
                continue
            events[ev_id] = _event(ev_id, sid, str(data.get("model") or state["model"]), "turn", ms, tokens)
            # to be taken off the next total; a later line under the same id takes the earlier one's place, as its row does
            state.setdefault("open", {})[ev_id] = [events[ev_id][5], *tokens]
        elif etype == "session.shutdown":
            metrics = data.get("modelMetrics")
            runs = []
            for model, value in (metrics.items() if isinstance(metrics, dict) else ()):
                if not isinstance(value, dict):
                    continue
                tokens = _tokens(value["usage"] if isinstance(value.get("usage"), dict) else value)
                if tokens is None:
                    continue
                before = state["totals"].get(model)
                state["totals"][model] = tokens
                if before and all(now >= old for now, old in zip(tokens, before)):
                    tokens = tuple(now - old for now, old in zip(tokens, before))
                runs.append((str(model), tokens))
            counted = {}
            for name, *tokens in (state.get("open") or {}).values():
                counted[name] = [a + b for a, b in zip(counted.get(name, (0, 0, 0, 0)), tokens)]
            state["open"] = {}
            # what the totals hold beyond the calls of this run that are already counted one by one
            left = max(0, sum(sum(t) for _, t in runs) - sum(sum(c) for c in counted.values()))
            mark = obj.get("id") or ms
            for model, tokens in runs:
                rest = (0, 0, 0, 0)  # a run with records: its calls are all counted one by one
                if not state["calls"]:
                    rest = beyond(tokens, counted.get(canonical_model(model), rest), left)
                    left -= sum(rest)
                ev_id = "copilot:%s:shutdown:%s" % (sid, model)
                if state.setdefault("first", {}).setdefault(model, mark) != mark:
                    ev_id = "copilot:%s:shutdown:%s:%s" % (sid, mark, model)
                if any(rest):
                    events[ev_id] = _event(ev_id, sid, model, "session", ms, rest)
                else:  # nothing beyond the calls: take back what an earlier reading put here
                    events.pop(ev_id, None)
                    conn.execute("DELETE FROM events WHERE id=?", (ev_id,))

    if is_dsbot_temp_dir(cwd or state["cwd"]):
        events = {}
    insert_events(conn, events.values())
    if events or conn.execute("SELECT 1 FROM sessions WHERE source='copilot' AND id=?", (sid,)).fetchone():
        upsert_sessions(conn, [("copilot", sid, title, cwd or state["cwd"])])
    meta_set_json(conn, key, dict(state, **lines.mark))
    return len(events)


def ingest(conn, roots=None):
    """Ingest the appended part of every session log."""
    files, events, sessions = 0, 0, 0
    for root in discover_roots(custom_roots=roots):
        for path in sorted(root.glob("*/events.jsonl")):
            files += 1
            try:
                signature = file_signature(path)
                if (path.parent / "workspace.yaml").is_file():
                    signature += file_signature(path.parent / "workspace.yaml")
                if meta_json(conn, "copilot_seen_v2:" + str(path)) == signature:
                    continue
                found = _ingest_log(conn, path)
            except OSError:
                continue
            meta_set_json(conn, "copilot_seen_v2:" + str(path), signature)
            events += found
            sessions += 1 if found else 0
    return {"files": files, "events": events, "sessions": sessions, "excluded": 0}
