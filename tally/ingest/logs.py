"""What the readers of append-only logs share: each call once, however often and wherever it is written."""

import json
import re

from ..db import insert_events, meta_json, meta_set_json, upsert_sessions
from .utils import LineScan


# What a row that is not understood raises. It costs that row, never the run.
ODD = (AttributeError, KeyError, TypeError, ValueError, OverflowError)
# A copy of a session can be named after its parent's first message, with this behind it.
COPIED = re.compile(r"\((?:branch|fork)(?: \d+)?\)$", re.I)


def number(value):
    """A token count or a time in ms as written; nothing is 0. Anything else makes the row one not understood."""
    if value is None:
        return 0
    if type(value) in (int, float) and 0 <= value < 10**14 and value == int(value):
        return int(value)
    raise ValueError("not a number")


def table(value):
    return value if isinstance(value, dict) else {}


def text(value):
    return value.strip() if isinstance(value, str) else ""


def given_title(value):
    """The name somebody gave a session, or nothing when it may repeat what was first said."""
    title = text(value)
    return "" if COPIED.search(title) else title


def first_time(state, name, ms):
    """When the first item of an answer was written. Its other items, and its copies in a branch, keep their own times, so
    every file that holds the answer finds the same one. `state` is the file's memory."""
    recent = state.setdefault("recent", {})
    recent[name] = first = min(recent.pop(name, ms), ms)
    if len(recent) > 8:
        del recent[next(iter(recent))]
    return first


def total(row):
    return sum(row[10:13]) + row[14]


def keep_larger(found, row):
    """Tools write one call several times while it streams: the fullest copy stands."""
    if row[0] not in found or total(row) > total(found[row[0]]):
        found[row[0]] = row


def insert_larger(conn, rows):
    """As insert_events, but a stored call only ever grows: a copy of it (a fork, a resume) does not move it."""
    sql = "SELECT input + cache_read + cache_write + output FROM events WHERE id=?"
    insert_events(conn, [r for r in rows if total(r) > (conn.execute(sql, (r[0],)).fetchone() or (-1,))[0]])


def json_object(raw):
    try:
        obj = json.loads(raw)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def scan_logs(conn, source, paths, parse, wanted=()):
    """Give `parse(line, path, state, found, sessions)` every new line of every log.

    It puts calls into `found` (see keep_larger) and {"title", "project"} into `sessions` by session id. `state` is
    the file's own memory between runs.
    """
    files = events = 0
    sessions = {}
    for path in paths:
        key = "%s_file_v1:%s" % (source, path)
        state = meta_json(conn, key) or {"offset": 0}
        found = {}
        try:
            lines = LineScan(path, state)
            files += 1
            if not lines.changed:
                continue
            if lines.reset:
                state = {"offset": 0}
            for raw in lines:
                if wanted and not any(mark in raw for mark in wanted):
                    continue
                line = json_object(raw)
                if line is None:
                    continue
                try:
                    parse(line, path, state, found, sessions)
                except ODD:
                    continue
        except OSError:
            continue
        insert_larger(conn, found.values())
        events += len(found)
        meta_set_json(conn, key, {**state, **lines.mark})
    upsert_sessions(conn, [(source, i, s.get("title", ""), s.get("project", "")) for i, s in sessions.items()])
    return {"files": files, "events": events, "sessions": len(sessions), "excluded": 0}
