"""Open WebUI: <data dir>/webui.db, table chat_message (one row per message, with the provider's `usage`).

Format checked against its source (models/chat_messages.py, utils/response.py `normalize_usage`; commit 8f8ff29). A
cloned chat repeats its messages under another chat id. Chat titles are not read: with titling off, a title is the
first message.
"""

import os
import sqlite3
import sys
from pathlib import Path

from ..config import HOME
from ..db import insert_events, make_event, meta_json, meta_set_json, readonly_sqlite
from .utils import count, dedupe_paths, env_paths, file_signature, garbled, iso_ms, json_object, xdg_config_home


def discover_dbs(custom_roots=None):
    if custom_roots is not None:
        roots = [Path(r) for r in custom_roots]
    else:
        # DATA_DIR is Open WebUI's own setting; ~/.open-webui is what its README starts it with
        roots = env_paths("TALLY_OPENWEBUI_DIR") + env_paths("DATA_DIR") + [HOME / ".open-webui"]
        bases = [xdg_config_home(HOME)]
        if sys.platform == "darwin":
            bases.append(HOME / "Library/Application Support")
        appdata = (os.environ.get("APPDATA") or "").strip()
        if appdata:
            bases.append(Path(appdata))
        roots += [base / "open-webui/data" for base in bases]
    return dedupe_paths(r / "webui.db" for r in roots)


SOURCE_META = [{
    "id": "openwebui", "label": "Open WebUI", "paths_fn": discover_dbs, "checked": "code",
    "partly": "Only replies for which the model's server reported usage are counted; a server shared by several "
              "people counts everybody's.",
    "missing": "无本地数据库", "missing_en": "No local database found",
}]


def _row(row):
    usage = json_object(row["usage"] or "")
    if usage is None:
        return None
    details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details")
    details = details if isinstance(details, dict) else {}
    if garbled(usage, ("input_tokens", "prompt_tokens", "output_tokens", "completion_tokens",
                       "cache_read_input_tokens", "cache_creation_input_tokens")) or garbled(details, ("cached_tokens",)):
        return None
    # either name, as Open WebUI itself reads them (chat_messages.py `_token_columns`)
    total = count(usage.get("input_tokens") or usage.get("prompt_tokens"))
    output = count(usage.get("output_tokens") or usage.get("completion_tokens"))
    read = count(usage.get("cache_read_input_tokens") or details.get("cached_tokens"))
    write = count(usage.get("cache_creation_input_tokens"))
    # Anthropic's own shape has the cache counts beside the input; every OpenAI shape has them inside it
    beside = ("cache_read_input_tokens" in usage or "cache_creation_input_tokens" in usage) and not (
        details or "prompt_tokens" in usage)
    fresh = total if beside else max(0, total - read - write)
    ms = iso_ms(row["created_at"])
    model = str(row["model_id"] or "")
    if not model or not ms or not (fresh or read or write or output):
        return None
    chat = str(row["chat_id"])
    mid = str(row["id"])
    mid = mid[len(chat) + 1:] if mid.startswith(chat + "-") else mid
    return make_event("openwebui:%s" % mid, "openwebui", chat, "Open WebUI", "openwebui", model, "turn", ms,
                      fresh, read, write, output)


def ingest(conn, roots=None):
    files, events, sessions = 0, 0, set()
    for path in discover_dbs(roots):
        if not path.is_file():
            continue
        files += 1
        key = "openwebui_db_v1:" + str(path)
        try:
            signature = file_signature(path)
            if meta_json(conn, key) == signature:
                continue
            source = readonly_sqlite(path)
            try:
                rows = {}
                for found in source.execute(
                        "SELECT id, chat_id, model_id, usage, created_at FROM chat_message "
                        "WHERE role='assistant' AND usage IS NOT NULL ORDER BY created_at, id"):
                    row = _row(found)
                    if row and not conn.execute(  # a clone's copy, or an older copy of the database
                            "SELECT 1 FROM events WHERE id=? AND (session<>? OR output>?)",
                            (row[0], row[2], row[14])).fetchone():
                        rows.setdefault(row[0], row)
            finally:
                source.close()
        except (OSError, sqlite3.Error):  # also a database that is encrypted or older than this table
            continue
        insert_events(conn, rows.values())
        events += len(rows)
        sessions.update(row[2] for row in rows.values())
        meta_set_json(conn, key, signature)
    return {"files": files, "events": events, "sessions": len(sessions), "excluded": 0}
