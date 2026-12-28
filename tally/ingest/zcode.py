"""Z.ai's ZCode: <home>/.zcode/cli/db/db.sqlite, table model_usage, one row per attempt.

Checked against the maker's source (zai-org/ZCode, 82a618d4), apps/zcode-cli/packages:
adapters/src/storage/session-store/repositories/usage.ts:654-690 (the input holds the cache; output holds the
reasoning) and core/src/runtime/methods/usage-observability.ts:105-110 (what goes into which column).
Logs that older versions kept are described by nobody but another tracker and are not read.
"""

import re
import sqlite3
from pathlib import Path

from ..config import HOME
from ..db import insert_events, make_event, meta_json, meta_set_json, readonly_sqlite, upsert_sessions
from .logs import ODD, given_title, number, text
from .utils import dedupe_paths, env_paths, file_signature

COLUMNS = ("id, session_id, query_source, provider_id, model_id, started_at, completed_at, duration_ms, "
           "time_to_first_token_ms, input_tokens, output_tokens, cache_creation_input_tokens, cache_read_input_tokens, "
           "provider_total_tokens, computed_total_tokens")


def _roots():
    based = [base / ".zcode" for base in env_paths("ZCODE_DATA_BASE_DIR")]
    return dedupe_paths(env_paths("TALLY_ZCODE_DIR") + based + env_paths("ZCODE_STORAGE_DIR") + [HOME / ".zcode"])


SOURCE_META = [{
    "id": "zcode",
    "label": "ZCode",
    "paths_fn": _roots,
    "missing": "无本地用量库",
    "missing_en": "No local usage database found",
    "checked": "code",
    "partly": "Only the database is read, not the logs older versions kept.",
}]


def _call(row, session):
    total_input, read, write, out = (number(row.get(k)) for k in (
        "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens"))
    cache = read + write
    total = number(row.get("provider_total_tokens")) or number(row.get("computed_total_tokens"))
    # The tool's own rule: the input holds the cache, unless only the sum with the cache beside it fits the total.
    beside = total and abs(total - (total_input + cache + out)) < abs(total - (total_input + out))
    inp = total_input if beside else max(0, total_input - cache)
    ms = number(row.get("completed_at")) or number(row.get("started_at"))
    if not (inp or cache or out) or not ms or not row.get("id"):
        return None
    kind = "compaction" if "compact" in text(row.get("query_source")) else "turn"
    return make_event("zcode:%s" % row["id"], "zcode", session, "ZCode", text(row.get("provider_id"))[:40] or "unknown",
                      text(row.get("model_id")) or "unknown", kind, ms, inp, read, write, out,
                      duration_ms=row.get("duration_ms"), ttft_ms=row.get("time_to_first_token_ms"))


def _sessions(src):
    """{id: (title, project)}. A title is taken only when nothing of it can be the first message."""
    cols = {r[1] for r in src.execute("PRAGMA table_info(session)")}
    source = "title_source" if "title_source" in cols else "NULL"
    parent = "parent_id" if "parent_id" in cols else "NULL"
    found = {}
    for ident, folder, title, kind, forked in src.execute(
            "SELECT id, directory, title, %s, %s FROM session" % (source, parent)):
        # "first_input" is the first message. A copy of a session is called "generated" too, and is named after its
        # parent with a number, whatever the parent was called: session-fork-commit/builders.ts:141-149.
        copy = forked or re.search(r"\(\d+\)$", text(title))
        ours = kind == "custom" or (kind == "generated" and not copy)
        found[ident] = (given_title(title) if ours else "", text(folder))
    return found


def _database(conn, path):
    key = "zcode_db_v1:%s" % path
    try:
        signature = file_signature(path)
        if meta_json(conn, key) == signature:
            return 0
        src = readonly_sqlite(path)
        try:
            sessions = _sessions(src)
            events, seen = [], set()
            for row in src.execute("SELECT %s FROM model_usage" % COLUMNS):
                try:
                    session = text(row["session_id"])
                    event = _call(dict(row), session)
                except ODD:
                    continue
                seen.add(session)
                if event:
                    events.append(event)
        finally:
            src.close()
    except (OSError, sqlite3.Error):
        return 0
    insert_events(conn, events)
    upsert_sessions(conn, [("zcode", i, *sessions.get(i, ("", ""))) for i in seen])
    meta_set_json(conn, key, signature)
    return len(events)


def ingest(conn, roots=None):
    roots = [Path(r) for r in (_roots() if roots is None else roots)]
    databases = [p for p in (root / "cli/db/db.sqlite" for root in roots) if p.is_file()]
    events = sum(_database(conn, path) for path in databases)
    return {"files": len(databases), "events": events, "sessions": 0, "excluded": 0}
