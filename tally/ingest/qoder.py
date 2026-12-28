"""Alibaba's Qoder and Qoder CN: <config>/projects/<folder>/<session>.jsonl, rows like Claude Code's.

Checked against the maker's package @qoder-ai/qodercli 1.2.7 (and @qodercn-ai/qoderclicn), bundle/qodercli.js:
line 98 (function Nar: the input holds what was read from and written to the cache), line 454 (function k4c: the
token counts are kept only for a model on the user's own key, or with QODER_EXPOSE_TOKEN_USAGE=1; otherwise they are
written as zeros, and those are no calls).
A branch copies lines with their times (bundle/qodercli.js:456, buildForkEntries).
The desktop app's list of imported sessions is known from tokscale's reader only. It only ever takes calls away.
"""

import sqlite3
import sys

from ..config import HOME
from ..db import make_event, meta_json, meta_set_json, readonly_sqlite, take_back
from .logs import first_time, given_title, keep_larger, number, scan_logs, table, text
from .utils import dedupe_paths, env_paths, iso_ms, xdg_config_home


def _cli_roots():
    return dedupe_paths(env_paths("TALLY_QODER_DIR") + env_paths("QODER_CONFIG_DIR") + [HOME / ".qoder"])


def _cn_roots():
    return dedupe_paths(env_paths("TALLY_QODERCN_DIR") + env_paths("QODERCN_CONFIG_DIR") + [HOME / ".qoder-cn"])


def _ledgers(prefix):
    """The desktop app's list of sessions it took over from other tools."""
    bases = env_paths("APPDATA") + [HOME / "Library/Application Support", HOME / "AppData/Roaming",
                                    xdg_config_home(HOME)]
    return dedupe_paths(p for base in bases for p in sorted(base.glob(prefix + "*/sessionMigration.sqlite")))


SOURCE_META = [
    {
        "id": "qoder",
        "label": "Qoder",
        "paths_fn": _cli_roots,
        "missing": "无本地会话日志",
        "missing_en": "No local session logs found",
        "checked": "code",
        "partly": "Token counts are written only for models on your own key, or with QODER_EXPOSE_TOKEN_USAGE=1.",
    },
    {
        "id": "qodercn",
        "label": "Qoder CN",
        "paths_fn": _cn_roots,
        "missing": "无本地会话日志",
        "missing_en": "No local session logs found",
        "checked": "code",
        "partly": "Token counts are written only for models on your own key, or with QODERCN_EXPOSE_TOKEN_USAGE=1.",
    },
]


def _imports(ledgers):
    """{session id or log path: when it was imported}. What is older than that was another tool's."""
    found = {}
    for path in ledgers:
        if not path.is_file():
            continue
        try:
            src = readonly_sqlite(path)
            try:
                for row in src.execute("SELECT * FROM migration_ledger"):
                    row = dict(row)
                    when = iso_ms(row.get("imported_at")) or sys.maxsize
                    for key in (row.get("target_session_id"), row.get("target_jsonl_path")):
                        if key:
                            found[str(key)] = max(when, found.get(str(key), 0))
            finally:
                src.close()
        except sqlite3.OperationalError as e:
            if "no such" not in str(e):
                raise  # it is there but cannot be read now: nothing is read without it
        except sqlite3.DatabaseError:
            continue
    return found


def _reader(source, agent, imported, left_out, taken):
    def parse(obj, path, state, found, sessions):
        session = text(obj.get("sessionId")) or (
            path.parent.parent.name if path.parent.name == "subagents" else path.stem)
        kind = obj.get("type")
        cutoff = max(imported.get(session, 0), imported.get(str(path), 0))
        if cutoff:
            taken.add(session)
        if kind in ("custom-title", "ai-title"):
            # An imported session's name came with it from the other tool, which may have used the first message.
            title = "" if cutoff else given_title(obj.get("customTitle" if kind == "custom-title" else "aiTitle"))
            if kind == "custom-title":
                state["named"] = True
            if title and (kind == "custom-title" or not state.get("named")):
                sessions.setdefault(session, {})["title"] = title
            return
        if kind != "assistant" or obj.get("isApiErrorMessage"):
            return
        message = table(obj.get("message"))
        usage = table(message.get("usage"))
        total, read, write, out = (number(usage.get(k)) for k in (
            "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens"))
        model = text(message.get("model"))
        ident = text(message.get("id")) or text(obj.get("uuid"))
        ms = iso_ms(obj.get("timestamp"))
        if not (total or read or write or out) or not (ident and ms) or model.startswith("<"):
            return
        # The tool's input holds what was read from and written to the cache.
        inp = total - read - write if total >= read + write else total
        # Some servers count their messages from the start again: the size of the question tells two apart, and where
        # that is the same too, the time.
        name = "%s:%s:%d" % (source, ident, total)
        ms = first_time(state, name, ms)
        key = "%s:%d" % (name, ms)
        if ms < cutoff:
            left_out.add(key)
        if key in left_out:  # also a fork's copy of an imported call, which its own session does not give away
            return
        keep_larger(found, make_event(
            key, source, session, agent, "unknown", model or "unknown", "turn", ms,
            inp, read, write, out,
            cache_write_1h=number(table(usage.get("cache_creation")).get("ephemeral_1h_input_tokens"))))
        cwd = text(obj.get("cwd"))
        if cwd:
            sessions.setdefault(session, {})["project"] = cwd

    return parse


def _is_session(path):
    if path.name.endswith(".checkpoints.jsonl"):
        return False
    return not (path.name == "journal.jsonl" and "subagents" in path.parts)


def _ingest(conn, source, agent, roots, ledgers):
    paths = [p for root in roots for p in sorted((root / "projects").rglob("*.jsonl")) if _is_session(p)]
    try:
        current = _imports(ledgers) if paths else {}
    except sqlite3.Error:
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}
    # What was imported once stays imported, also when the app and its list are gone.
    known = meta_json(conn, source + "_imports_v1") or {}
    imported = {k: max(known.get(k, 0), current.get(k, 0)) for k in {*known, *current}}
    if imported != known:  # what was read without knowing this is read again
        conn.execute("DELETE FROM meta WHERE k GLOB ?", (source + "_file_v1:*",))
    left_out = set(meta_json(conn, source + "_left_out_v1") or [])
    taken = set(imported)  # sessions whose name may have come with them from the other tool
    result = scan_logs(conn, source, paths, _reader(source, agent, imported, left_out, taken),
                       wanted=(b'"usage"', b'-title"'))
    # Calls stored before the list was there, and copies of them in forks, are taken back (db.keep_rows).
    conn.executemany("DELETE FROM events WHERE id=?", [(key,) for key in left_out])
    conn.executemany("DELETE FROM events WHERE source=? AND session=? AND time<?",
                     [(source, session, when) for session, when in imported.items()])
    for session in taken:
        take_back(conn, "title", "source=? AND id=?", (source, session))
    meta_set_json(conn, source + "_imports_v1", imported)
    meta_set_json(conn, source + "_left_out_v1", sorted(left_out))
    return result


def ingest(conn, roots=None, ledgers=None):
    return _ingest(conn, "qoder", "Qoder", _cli_roots() if roots is None else roots,
                   _ledgers("com.qoder.") if ledgers is None else ledgers)


def ingest_cn(conn, roots=None, ledgers=None):
    return _ingest(conn, "qodercn", "Qoder CN", _cn_roots() if roots is None else roots,
                   _ledgers("com.qodercn.") if ledgers is None else ledgers)
