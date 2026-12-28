"""MiniMax Code (`mcode`): <data>/v2/sessions/YYYY/MM/DD/<time>-<session>/messages.jsonl, with manifest.json.

Checked against the maker's package @minimax-ai/code 0.9.3: chunks/chunk-FMOKFD75.js:7 (function se: input is what
the cache did not hold, output is all the completion) and chunks/chunk-OCIGGWG2.js:6540 (the four fields of a
message's usage). Snapshots, rewinds and forks repeat messages under their ids.
What `mcode exec --output-format stream-json` prints has no place of its own and is not read.
"""

import json
import sqlite3

from ..config import HOME
from ..db import make_event, meta_json, meta_set_json, readonly_sqlite, upsert_sessions
from .logs import given_title, keep_larger, number, scan_logs, table, text
from .utils import dedupe_paths, env_paths, file_signature

MANIFEST_LIMIT = 64 * 1024 * 1024


def _roots():
    named = env_paths("TALLY_MCODE_DIR") + env_paths("MINIMAX_DATA_DIR") + env_paths("MAVIS_DATA_DIR")
    profiles = sorted(HOME.glob(".minimax-*")) + sorted(HOME.glob(".mavis-*"))
    return dedupe_paths(named + [HOME / ".minimax", HOME / ".mavis"] + profiles)


SOURCE_META = [{
    "id": "mcode",
    "label": "MiniMax Code",
    "paths_fn": _roots,
    "missing": "无本地会话日志",
    "missing_en": "No local session logs found",
    "checked": "code",
}]


def _session(path, sessions_dir):
    """The id in the manifest beside the log, or beside the folder of its snapshots and rewinds."""
    for folder in path.parents:
        if folder == sessions_dir:
            break
        try:
            manifest = folder / "manifest.json"
            if manifest.stat().st_size > MANIFEST_LIMIT:
                return ""
            return text(table(json.loads(manifest.read_bytes())).get("sessionId"))
        except (OSError, ValueError):
            continue
    return ""


def _with_manifest(sessions_dir):
    """The logs whose session is named already. One read without its manifest would be passed over for good."""
    return [p for p in sorted(sessions_dir.rglob("*.jsonl")) if _session(p, sessions_dir)]


def _reader(sessions_dir):
    def parse(obj, path, state, found, sessions):
        message = table(obj.get("message"))
        usage = table(message.get("usage"))
        ident = text(obj.get("message_id"))
        ms = number(message.get("timestamp"))
        tokens = [number(usage.get(k)) for k in ("input", "cacheRead", "cacheWrite", "output")]
        if message.get("role") != "assistant" or not (ident and ms and any(tokens)):
            return
        state["session"] = state.get("session") or _session(path, sessions_dir)
        if not state["session"]:
            return
        provider = text(message.get("provider"))[:40] or "unknown"
        # A copy of a message keeps its time; an id that is only a number can come up again in another session.
        keep_larger(found, make_event("mcode:%s:%d" % (ident, ms), "mcode", state["session"], "MiniMax Code", provider,
                                      text(message.get("model")) or "unknown", "turn", ms, *tokens))

    return parse


def _names(conn, root):
    path = root / "v2/sqlite/runtime-state.sqlite"
    key = "mcode_db_v1:%s" % path
    if not path.is_file():
        return
    try:
        signature = file_signature(path)
        if meta_json(conn, key) == signature:
            return
        src = readonly_sqlite(path)
        try:
            rows = []
            for row in src.execute("SELECT session_id, record_json FROM local_runtime_sessions"):
                try:
                    record = table(json.loads(row["record_json"]))
                except (TypeError, ValueError):
                    continue
                # An "auto" title can be the start of the first message.
                title = given_title(record.get("title")) if record.get("titleSource") == "manual" else ""
                rows.append(("mcode", row["session_id"], title, text(record.get("workspaceDir"))))
        finally:
            src.close()
    except (OSError, sqlite3.Error):
        return
    upsert_sessions(conn, rows)
    meta_set_json(conn, key, signature)


def ingest(conn, roots=None):
    total = {"files": 0, "events": 0, "sessions": 0, "excluded": 0}
    for root in _roots() if roots is None else roots:
        sessions_dir = root / "v2/sessions"
        result = scan_logs(conn, "mcode", _with_manifest(sessions_dir), _reader(sessions_dir),
                           wanted=(b'"usage"',))
        _names(conn, root)
        total = {k: total[k] + result[k] for k in total}
    return total
