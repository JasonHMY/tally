"""Zed's own agent: <data dir>/threads/threads.db, one row per thread, its JSON plain or zstd.

Format checked against Zed's source (crates/agent/src/db.rs, thread.rs; commit 653d9b9). Zed keeps a running total of
all requests of a thread and, per turn, only its last request; neither has a time. So a thread is one row, its running
total, on the day it began. External agents run inside Zed are not in this database.
"""

import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

from ..config import HOME
from ..db import insert_events, make_event, meta_json, meta_set_json, readonly_sqlite, upsert_sessions
from .codex import _stdlib_zstd, _zstandard_pkg
from .utils import count, dedupe_paths, env_paths, file_signature, garbled, iso_ms, json_object, xdg_data_home


def discover_dbs(custom_roots=None):
    if custom_roots is not None:
        roots = [Path(r) for r in custom_roots]
    else:
        roots = env_paths("TALLY_ZED_DIR")
        if sys.platform == "darwin":
            roots.append(HOME / "Library/Application Support/Zed")
        flatpak = (os.environ.get("FLATPAK_XDG_DATA_HOME") or "").strip()
        if flatpak:
            roots.append(Path(flatpak) / "zed")
        roots += [xdg_data_home(HOME) / "zed", HOME / ".var/app/dev.zed.Zed/data/zed"]
        local = (os.environ.get("LOCALAPPDATA") or "").strip()
        if local:
            roots.append(Path(local) / "Zed")
    return dedupe_paths(r / "threads/threads.db" for r in roots)


SOURCE_META = [{
    "id": "zed", "label": "Zed", "paths_fn": discover_dbs, "checked": "code",
    "partly": "Zed keeps one running total per thread, not one per call: a thread's whole use counts on the day it "
              "began. Naming a thread is not counted.",
    "missing": "无本地线程库", "missing_en": "No local threads database found",
}]


def _unpack(data_type, data):
    if data_type != "zstd":
        return data
    if _stdlib_zstd is not None:
        return _stdlib_zstd.decompress(data)
    if _zstandard_pkg is not None:
        return _zstandard_pkg.ZstdDecompressor().decompressobj().decompress(data)
    zstd = shutil.which("zstd")
    if not zstd:
        raise ValueError("no zstd decoder")
    return subprocess.run([zstd, "-dc"], input=data, capture_output=True, check=True).stdout


def _project(paths, order):
    """The first folder the thread was opened with: the paths are stored sorted, `order` says where each one was."""
    paths = (paths or "").split("\n")
    places = (order or "").split(",")
    return paths[places.index("0")] if "0" in places and places.index("0") < len(paths) else paths[0]


def _ingest_db(conn, path):
    total, unread = 0, False
    key = "zed_db_v1:" + str(path)
    state = meta_json(conn, key) or {"signature": None, "threads": {}}
    signature = file_signature(path)
    if state["signature"] == signature:
        return 0
    source = readonly_sqlite(path)
    try:
        have = {row[1] for row in source.execute("PRAGMA table_info(threads)")}
        extra = [c for c in ("created_at", "folder_paths", "folder_paths_order") if c in have]
        seen = state["threads"]
        changed = [row["id"] for row in source.execute("SELECT id, updated_at FROM threads")
                   if seen.get(row["id"]) != row["updated_at"]]
        for tid in changed:
            columns = ", ".join(["updated_at", "data_type", "data"] + extra)
            row = source.execute("SELECT %s FROM threads WHERE id=?" % columns, (tid,)).fetchone()
            if row is None:
                continue
            row = dict(row)
            try:
                thread = json_object(_unpack(row["data_type"], row["data"]))
            except Exception:  # a damaged blob, or no zstd decoder here: tried again on the next run
                unread = True
                continue
            seen[tid] = row["updated_at"]
            if thread is None:
                continue
            usage = thread.get("cumulative_token_usage")
            model = thread.get("model")
            if not isinstance(usage, dict) or not isinstance(model, dict) or not model.get("model"):
                continue
            keys = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")
            tokens = [count(usage.get(k)) for k in keys]
            if garbled(usage, keys) or not any(tokens):
                continue
            if conn.execute("SELECT 1 FROM events WHERE id=? AND input+cache_read+cache_write+output>?",
                            ("zed:%s" % tid, sum(tokens))).fetchone():
                continue  # another copy of the database, from before the thread went on
            insert_events(conn, [make_event(
                "zed:%s" % tid, "zed", tid, "Zed", str(model.get("provider") or "zed"), str(model["model"]),
                "session", iso_ms(row.get("created_at") or row["updated_at"]), *tokens)])
            upsert_sessions(conn, [("zed", tid, thread.get("title") or "",
                                    _project(row.get("folder_paths"), row.get("folder_paths_order")))])
            total += 1
    finally:
        source.close()
    meta_set_json(conn, key, {"signature": None if unread else signature, "threads": seen})
    return total


def ingest(conn, roots=None):
    files, events = 0, 0
    for path in discover_dbs(roots):
        if not path.is_file():
            continue
        files += 1
        try:
            events += _ingest_db(conn, path)
        except (OSError, sqlite3.Error):
            continue
    return {"files": files, "events": events, "sessions": events, "excluded": 0}
