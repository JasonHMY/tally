"""Grok CLI ingestor: ~/.grok/sessions/<cwd>/<session>/updates.jsonl, one usage record per finished turn."""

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
    update = (obj.get("params") or {}).get("update") or {}
    usage = update.get("usage")
    if not isinstance(usage, dict):
        return
    when = int(obj.get("timestamp_us") or 0) // 1000 or iso_ms(obj.get("timestamp")) or fallback_ms
    for model, part in (usage.get("modelUsage") or {"unknown": usage}).items():
        total_in = int(part.get("inputTokens") or 0)
        cached = int(part.get("cachedReadTokens") or 0)
        written = int(part.get("cacheCreationTokens") or 0)
        ticks = part.get("costUsdTicks")
        yield make_event(
            "grok:%s:%s:%s" % (session, update.get("prompt_id") or when, model),
            "grok",
            session,
            "Grok",
            "xai",
            model,
            "turn",
            when,
            total_in - cached - written,  # inputTokens includes both cache parts
            cached,
            written,
            part.get("outputTokens"),  # already includes reasoningTokens
            reported_cost=ticks / 1e10 if ticks else None,  # 0 says no price, not that it was free
            duration_ms=part.get("apiDurationMs"),
        )


def ingest(conn, sessions_root=None):
    files = [p for root in ([sessions_root] if sessions_root else _roots()) for p in sorted(root.glob("*/*/updates.jsonl"))]
    total = 0
    for path in files:
        key = "grok_file_v1:" + str(path)
        state = meta_json(conn, key) or {"offset": 0}
        try:
            lines = LineScan(path, state)
            fallback_ms = int(path.stat().st_mtime * 1000)
        except OSError:
            continue
        if not lines.changed:
            continue
        session = path.parent.name
        events = []
        for raw in lines:
            if b'"usage"' not in raw or b"_x.ai/session/update" not in raw:
                continue
            try:
                events.extend(filter(has_numbers, _turn_events(json.loads(raw), session, fallback_ms)))
            except ValueError:
                continue
        insert_events(conn, events)
        total += len(events)
        try:
            summary = json.loads((path.parent / "summary.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            summary = {}
        title = summary.get("generated_title") or ""
        upsert_sessions(conn, [("grok", session, title, (summary.get("info") or {}).get("cwd") or "")])
        meta_set_json(conn, key, lines.mark)
    return {"files": len(files), "events": total}
