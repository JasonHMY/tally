"""A machine that may not send to the hub counts for itself, and one that may fetches that and sends it under its name
(docs/protocol.md). `hand_over` runs on the first, `take_over` on the second."""

import gzip
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import time
import zlib
from uuid import uuid4

from . import db

HOST = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.@-]*")  # never an option of ssh
CURSOR = re.compile(r"[0-9a-f]{32}")
KEPT = 8  # cursors of earlier answers that are known, besides the one asked with
PROGRAM = ".local/share/tally/current/collect.py"  # from the home folder: contrib/install-handover.sh
LINE = 65536  # a longer row is one the hub would not take either
BUSY = 3  # the exit status while a run there is still going on
WAIT = 120  # seconds for the whole of it. A count that takes longer goes on there, and a later run fetches it
# The most that is taken of an answer, far above a first one: 300 000 calls are about 11 MB packed.
PACKED, UNPACKED, LINES = 256 * 1024**2, 2 * 1024**3, 5_000_000
TOO_LARGE = "the-answer-from-the-other-machine-is-too-large"

# What was added or changed is noted in `moved` under a number that only grows, so that an answer can hold just what is
# new to whoever asks. The triggers stay in the database and see what any later run writes. Columns named: the ones that
# travel, so a mark alone is no change.
WATCHED = (
    ("moved_new", "INSERT ON events", "''"),
    ("moved_row", "UPDATE OF %s ON events" % db.EVENT_COLUMNS.split(", ", 1)[1], "''"),
    ("moved_session_new", "INSERT ON sessions", "new.source"),
    ("moved_session", "UPDATE OF title, project ON sessions", "new.source"),
)

# As the readers leave a row: written when it differs, and then due. A name is emptied only when it was taken back, and
# waits for that until there is one again, also while what comes later says nothing of it.
SESSION = (
    "INSERT INTO sessions (source, id, title, project, dirty) VALUES (?,?,?,?,?) ON CONFLICT(source, id) DO UPDATE SET "
    "title = CASE WHEN excluded.title <> '' OR excluded.%s THEN excluded.title ELSE title END, "
    "project = CASE WHEN excluded.project <> '' OR excluded.%s THEN excluded.project ELSE project END, "
    "dirty = %s "
    "WHERE (excluded.title <> '' AND excluded.title <> title) "
    "OR (excluded.project <> '' AND excluded.project <> project) OR excluded.dirty <> 1"
) % (db.waits("title"), db.waits("project"), db.state_of(*(
    "excluded.%s OR %s AND excluded.%s = ''" % (db.waits(column), db.waits(column), column) for column in db.TAKEN_BACK)))


class TransferError(Exception):
    """Only safe, fixed messages may reach the log."""


class NotNow(TransferError):
    """No fault: the other machine does not answer now and then, and the next run makes up for it."""


def track(conn):
    """Note from now on what changes. Where there were no notes, as after the database was built anew, no cursor from
    before counts, and whoever asks is given everything."""
    conn.execute("BEGIN IMMEDIATE")  # all of it or none
    found = conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='trigger' AND name GLOB 'moved_*'").fetchone()[0]
    if found != len(WATCHED):
        conn.execute("CREATE TABLE IF NOT EXISTS moved "
                     "(rev INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL, id TEXT NOT NULL, UNIQUE (source, id))")
        conn.execute("DELETE FROM moved")
        for name, event, source in WATCHED:
            conn.execute("CREATE TRIGGER IF NOT EXISTS %s AFTER %s BEGIN "
                         "DELETE FROM moved WHERE source=%s AND id=new.id; "
                         "INSERT INTO moved (source, id) VALUES (%s, new.id); END" % (name, event, source, source))
        conn.execute("DELETE FROM meta WHERE k='handed'")


def hand_over(conn, cursor, failed, out):
    """Write to `out` what is new since `cursor`, all of one moment. Returns how many calls and sessions.

    A cursor is a name of its own for one answer, not a count: a backup put back would reach the same count again, but it
    does not know the names that were made after it."""
    count = [0, 0]
    token = uuid4().hex
    with conn:
        conn.execute("BEGIN")
        handed = db.meta_json(conn, "handed") or []  # [cursor, how far the notes were] of the last answers
        last = conn.execute("SELECT IFNULL(MAX(rev), 0) FROM moved").fetchone()[0]
        since = next((rev for name, rev in handed if name == cursor), None)
        new = ("", "") if since is None else (
            " WHERE id IN (SELECT id FROM moved WHERE source='' AND rev>%d)" % since,
            " WHERE (source, id) IN (SELECT source, id FROM moved WHERE source<>'' AND rev>%d)" % since)
        with gzip.GzipFile(filename="", mode="wb", fileobj=out, compresslevel=1, mtime=0) as stream:
            def say(value):
                line = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode() + b"\n"
                if len(line) > LINE:
                    return 0
                stream.write(line)
                return 1

            say({"v": 1, "schema": db.SCHEMA_VERSION, "cursor": token, "failed": failed})
            for row in conn.execute("SELECT %s FROM events%s" % (db.EVENT_COLUMNS, new[0])):
                count[0] += say(["e", *row])
            for source, sid, title, project, dirty in conn.execute(
                    "SELECT source, id, title, project, dirty FROM sessions" + new[1]):
                title = "" if db.holds_secret(title) else title
                count[1] += say(["s", source, sid, title, project, dirty if dirty in (4, 5, 6) else 1])
            say(["end"])  # without it, the answer is not whole, however well it is packed
    with conn:  # the one asked with stays known: the answer may get lost, and it is asked with again
        asked = [] if since is None else [[cursor, since]]
        db.meta_set_json(conn, "handed", [x for x in handed if x[0] != cursor][1 - KEPT:] + asked + [[token, last]])
    return count


def _store(conn, answer):
    """All of an answer, or none of it. Returns the tools that could not be read on the other machine."""
    with gzip.GzipFile(fileobj=answer, mode="rb") as stream, conn:
        head = json.loads(stream.readline(LINE + 1))
        if head["v"] != 1 or head["schema"] != db.SCHEMA_VERSION:
            raise TransferError("the-other-machine-runs-another-version")
        kind, size, lines = "", 0, 1
        while line := stream.readline(LINE + 1):
            size, lines = size + len(line), lines + 1
            if size > UNPACKED or lines > LINES:
                raise TransferError(TOO_LARGE)
            kind, *row = json.loads(line)
            if kind == "e":
                conn.execute(db.INSERT_SQL, row)
            elif kind == "s":
                conn.execute(SESSION, row)
            elif kind != "end":
                raise ValueError
        if kind != "end" or not CURSOR.fullmatch(head["cursor"]):
            raise ValueError
        db.meta_set(conn, "cursor", head["cursor"])
        if lines > 2:  # rows that the reader there named: see db._renormalize
            conn.execute("DELETE FROM meta WHERE k='normalized'")
        return [name for name in head["failed"] if re.fullmatch("[a-z0-9_]{1,40}", name)]


def _fetch(command, answer):
    """The exit status of `command`, its output in `answer`. Ended when it takes too long or says too much."""
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=answer, stderr=subprocess.DEVNULL) as process:
        until = time.monotonic() + WAIT
        try:
            while True:
                try:
                    process.wait(0.2)
                except subprocess.TimeoutExpired:
                    if time.monotonic() > until:
                        raise NotNow("the-other-machine-takes-long") from None
                if os.fstat(answer.fileno()).st_size > PACKED:
                    raise TransferError(TOO_LARGE)
                if process.returncode is not None:
                    return process.returncode
        finally:
            process.kill()  # nothing when it has ended


def take_over(conn, host, data, ssh_config=None):
    """Fetch what is new on `host` into `conn`, a database in `data` that holds nothing but what came from there. One
    connection, tried once."""
    cursor = db.meta_get(conn, "cursor", "")
    command = [
        "ssh", "-T", "-o", "BatchMode=yes", *(["-F", ssh_config] if ssh_config else []), host,
        "nice -n 10 python3 -I -B %s --hand-over=%s" % (PROGRAM, cursor if CURSOR.fullmatch(cursor) else ""),
    ]
    with tempfile.TemporaryFile(dir=data) as answer:
        try:
            code = _fetch(command, answer)
        except OSError:
            raise TransferError("no-ssh-here") from None
        if code == 255:  # ssh's own: off, asleep, no network, or it wants a password
            raise NotNow("cannot-reach-the-other-machine")
        if code == BUSY:
            raise NotNow("the-other-machine-is-still-counting")
        if code:
            raise TransferError("the-other-machine-could-not-count")
        answer.seek(0)
        try:
            return _store(conn, answer)
        except (OSError, EOFError, zlib.error, ValueError, TypeError, KeyError, sqlite3.Error):
            raise TransferError("bad-answer-from-the-other-machine") from None
