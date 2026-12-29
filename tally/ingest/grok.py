"""Grok CLI ingestor: ~/.grok/sessions/<cwd>/<session>/updates.jsonl, one usage record per finished turn."""

import hashlib
import json

from ..config import HOME
from ..db import insert_events, make_event, meta_json, meta_set_json, upsert_sessions
from .utils import LineScan, dedupe_paths, env_paths, has_numbers, iso_ms, openbot_account_paths

GROK_SESSIONS = HOME / ".grok/sessions"


def _roots():
    accounts = openbot_account_paths(HOME, "sessions")
    return dedupe_paths(env_paths("TALLY_GROK_DIR", split_comma=True) + [GROK_SESSIONS] + accounts)


SOURCE_META = [
    {
        "id": "grok",
        "label": "Grok",
        "paths_fn": _roots,
        "missing": "无本地日志",
        "missing_en": "No local logs found",
    }
]


def _turn_events(obj, session, fallback_ms):
    """(model as the line says it, the line's own time or 0, its prompt id or None, row) for each model of a turn."""
    update = (obj.get("params") or {}).get("update") or {}
    usage = update.get("usage")
    if not isinstance(usage, dict):
        return
    stamped = int(obj.get("timestamp_us") or 0) // 1000 or iso_ms(obj.get("timestamp"))
    prompt = update.get("prompt_id")
    # A turn that says neither is known by what it says, so that it has one id wherever and whenever it is read.
    name = prompt or stamped or "line-" + hashlib.blake2b(
        json.dumps(update, sort_keys=True).encode(), digest_size=8).hexdigest()
    when = stamped or fallback_ms
    for model, part in (usage.get("modelUsage") or {"unknown": usage}).items():
        total_in = int(part.get("inputTokens") or 0)
        cached = int(part.get("cachedReadTokens") or 0)
        written = int(part.get("cacheCreationTokens") or 0)
        ticks = part.get("costUsdTicks")
        calls = part.get("modelCalls")
        # Several calls in one record are a total: as `session` no version of the hub takes it for one long prompt or
        # calls it one request. Their number is not kept, the row still counts as one.
        kind = "session" if isinstance(calls, int) and calls > 1 else "turn"
        yield model, stamped, prompt, make_event(
            "grok:%s:%s:%s" % (session, name, model),
            "grok",
            session,
            "Grok",
            "xai",
            model,
            kind,
            when,
            total_in - cached - written,  # inputTokens includes both cache parts
            cached,
            written,
            part.get("outputTokens"),  # already includes reasoningTokens
            reported_cost=ticks / 1e10 if ticks else None,  # 0 says no price, not that it was free
            duration_ms=part.get("apiDurationMs"),
        )


def _as_counted(conn, found, whole, known):
    """The rows to store. A turn that says no time has the file's, which moves with every line written to it: what is
    counted keeps the time it has. Up to 2.9.1 one that says no prompt either had that time in its id. Read from the
    start of its log (`whole`), it is known by its numbers and keeps that id. `known`: the id by today's rule -> that
    older one, kept with the log so that the same line written again is that row too.
    """
    taken = {row[0] for _, stamped, prompt, row in found if stamped or prompt}  # ids the log says itself
    taken.update(known.values())
    rows = []
    for model, stamped, prompt, row in found:
        if not stamped:
            event_id = known.get(row[0], row[0])
            if whole and not prompt and event_id == row[0] and not conn.execute(
                    "SELECT 1 FROM events WHERE id=?", (event_id,)).fetchone():
                for old, at in conn.execute(
                        "SELECT id, time FROM events WHERE source='grok' AND session=? AND input=? AND cache_read=? "
                        "AND cache_write=? AND output=? ORDER BY time, id", (row[2], *row[10:13], row[14])):
                    if old == "grok:%s:%d:%s" % (row[2], at, model) and old not in taken:
                        event_id = known[row[0]] = old
                        taken.add(old)
                        break
            held = conn.execute("SELECT time FROM events WHERE id=?", (event_id,)).fetchone()
            row = (event_id, *row[1:9], held[0] if held else row[9], *row[10:])
        rows.append(row)
    return rows


def ingest(conn, sessions_root=None):
    files = [p for root in ([sessions_root] if sessions_root else _roots()) for p in sorted(root.glob("*/*/updates.jsonl"))]
    total = 0
    for path in files:
        key = "grok_file_v2:" + str(path)  # v2: every log is read once more, for the kind
        state = meta_json(conn, key) or {"offset": 0}
        try:
            lines = LineScan(path, state)
            fallback_ms = int(path.stat().st_mtime * 1000)
        except OSError:
            continue
        if not lines.changed:
            continue
        session = path.parent.name
        found, whole, known = [], not lines.offset, dict(state.get("ids") or {})
        for raw in lines:
            if b'"usage"' not in raw or b"_x.ai/session/update" not in raw:
                continue
            try:
                turns = _turn_events(json.loads(raw), session, fallback_ms)
                found.extend(turn for turn in turns if has_numbers(turn[3]))
            except ValueError:
                continue
        events = _as_counted(conn, found, whole, known)
        insert_events(conn, events)
        total += len(events)
        try:
            summary = json.loads((path.parent / "summary.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            summary = {}
        title = summary.get("generated_title") or ""
        upsert_sessions(conn, [("grok", session, title, (summary.get("info") or {}).get("cwd") or "")])
        meta_set_json(conn, key, dict(lines.mark, **({"ids": known} if known else {})))
    return {"files": len(files), "events": total}
