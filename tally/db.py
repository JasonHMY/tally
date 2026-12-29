"""SQLite storage layer for Tally."""

import ctypes
import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
import weakref
from pathlib import Path

from . import config as _cfg
from .config import canonical_model, infer_provider, zone_offset
from .projects import project_key

SCHEMA_VERSION = 10

EVENT_COLUMNS = (
    "id, source, session, agent, provider, model, raw_model, fingerprint, kind, time, "
    "input, cache_read, cache_write, cache_write_1h, output, reported_cost, "
    "duration_ms, ttft_ms"
)
_COLS = [c.strip() for c in EVENT_COLUMNS.split(",")]


def upsert_sql(extra_cols=(), dirty=1):
    """Insert a row, or update it only when something really changed (then it is due for the next push)."""
    cols = _COLS + list(extra_cols)
    data = [c for c in cols[1:] if c not in ("device", "calls")] + ["calls"]
    return (
        "INSERT INTO events (%s, dirty) VALUES (%s, %d) ON CONFLICT(id) DO UPDATE SET %s, dirty=%d "
        "WHERE %s(%s) IS NOT (%s)"
    ) % (
        ", ".join(cols),
        ",".join("?" * len(cols)),
        dirty,
        ", ".join("%s=excluded.%s" % (c, c) for c in data),
        dirty,
        "events.device=excluded.device AND " if "device" in cols else "",
        ", ".join("events." + c for c in data),
        ", ".join("excluded." + c for c in data),
    )


INSERT_SQL = upsert_sql()
INSERT_NEW_SQL = "INSERT OR IGNORE INTO events (%s, dirty) VALUES (%s, 1)" % (EVENT_COLUMNS, ",".join("?" * len(_COLS)))

MAX_EVENT_DURATION_MS = 86_400_000  # 24h upper bound to guard against corrupt timestamps
MAX_TOKENS, MAX_COST = 10**12, 10**6  # what the hub takes (hub.valid_event)
MAX_TIME_MS = 10**14

# sessions.dirty: 0 sent, 1 due, 2 refused. Or due, and a name was taken back, so that the hub is told to drop its own:
# 4 the title, 5 the project folder, 6 both. Each waits until the hub has answered or the name is there again.
TAKEN_BACK = {"title": 4, "project": 5}
BOTH_BACK = 6
NO_NAME = " "  # what such a name goes out as: an empty one never wipes what the hub has


def waits(column):
    """SQL: this name of the session waits to be taken back."""
    return "dirty IN (%d,%d)" % (TAKEN_BACK[column], BOTH_BACK)


def state_of(title, project):
    """SQL: sessions.dirty of a due row, from the conditions under which its names wait to be taken back."""
    return "CASE WHEN (%s) AND (%s) THEN %d WHEN %s THEN %d WHEN %s THEN %d ELSE 1 END" % (
        title, project, BOTH_BACK, title, TAKEN_BACK["title"], project, TAKEN_BACK["project"])


SENT_SESSION = "source, id, %s, %s" % tuple(
    "CASE WHEN %s AND %s='' THEN ' ' ELSE %s END" % (waits(column), column, column) for column in TAKEN_BACK)
# Up to 2.4.2 these could hold what was typed: a title made of the first message, a folder found in a message's text.
UNTRUSTED = {
    "title": ("kimi", "gemini_cli", "qwen_code", "opencode", "copilot"),
    "project": ("cline", "roo_code", "kilo_code"),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    session TEXT NOT NULL,
    agent TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    raw_model TEXT NOT NULL DEFAULT '',
    fingerprint TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    time INTEGER NOT NULL,
    input INTEGER NOT NULL,
    cache_read INTEGER NOT NULL,
    cache_write INTEGER NOT NULL,
    cache_write_1h INTEGER NOT NULL DEFAULT 0,
    output INTEGER NOT NULL,
    reported_cost REAL,
    duration_ms INTEGER,
    ttft_ms INTEGER,
    device TEXT NOT NULL DEFAULT '',
    calls INTEGER NOT NULL DEFAULT 1,
    dirty INTEGER NOT NULL DEFAULT 1,
    proof INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_events_dirty ON events(dirty) WHERE dirty=1;
CREATE INDEX IF NOT EXISTS idx_events_time ON events(time);
CREATE INDEX IF NOT EXISTS idx_events_session ON events(source, session);
CREATE INDEX IF NOT EXISTS idx_events_source_model ON events(source, model);
CREATE INDEX IF NOT EXISTS idx_events_fingerprint ON events(fingerprint);
CREATE TABLE IF NOT EXISTS sessions (
    source TEXT NOT NULL,
    id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    project TEXT NOT NULL DEFAULT '',
    dirty INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (source, id)
);
CREATE INDEX IF NOT EXISTS idx_sessions_dirty ON sessions(dirty) WHERE dirty=1;
CREATE TABLE IF NOT EXISTS devices (
    id TEXT PRIMARY KEY,
    label TEXT NOT NULL DEFAULT '',
    seen INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
"""


def tvshift(ms):
    """Epoch ms -> epoch seconds shifted into the configured timezone."""
    offset = zone_offset(ms)
    return ms / 1000.0 + (offset or 0)


def init_db(db_path=None, keep=False):
    """Create or migrate the cache database. A local cache is rebuilt from the logs on a schema bump.

    keep=True is for the hub: its rows may no longer exist on any machine, so it never drops them.
    """
    target = Path(db_path) if db_path else _cfg.DB_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=15)
    conn.execute("PRAGMA journal_mode=WAL")
    current_ver = conn.execute("PRAGMA user_version").fetchone()[0]
    if keep and current_ver != SCHEMA_VERSION and (
        current_ver or conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    ):
        conn.close()
        raise RuntimeError("hub database is schema %d, code needs %d: migrate it first" % (current_ver, SCHEMA_VERSION))
    if current_ver != SCHEMA_VERSION:
        if not keep:
            for table in ("events", "sessions", "meta"):
                conn.execute("DROP TABLE IF EXISTS " + table)
        conn.executescript(SCHEMA)
        conn.execute("PRAGMA user_version = %d" % SCHEMA_VERSION)
    else:
        conn.executescript(SCHEMA)
        known = {r[1] for r in conn.execute("PRAGMA table_info(events)")}
        # proof: how well a reader knows whose call it is (ingest/claude.py). It never leaves the machine.
        for name, default in (("calls", 1), ("proof", 0)):
            if name not in known:
                conn.execute("ALTER TABLE events ADD COLUMN %s INTEGER NOT NULL DEFAULT %d" % (name, default))
    if not keep and current_ver == SCHEMA_VERSION:
        _after_an_older_version(conn)
        _renormalize(conn)
    if not keep:
        forget_released_names(conn)
    conn.commit()
    conn.close()


def _after_an_older_version(conn):
    """A version from before `sent_here` counts its requests to the hub in `sent` alone. Where the two differ, one has sent
    since this one last did, or this one never has: what was noted as gone through, or as told to the hub, no longer
    holds. Once for each time."""
    changed = conn.execute(
        "INSERT OR REPLACE INTO meta (k, v) SELECT 'sent_here', v FROM meta "
        "WHERE k='sent' AND v IS NOT (SELECT v FROM meta WHERE k='sent_here')")
    if changed.rowcount > 0:
        conn.execute("DELETE FROM meta WHERE k IN ('limits_said', 'normalized')")


def _renormalize(conn):
    """Bring what an older version or price list called a model up to date. Only local caches do this behind the
    collector's back. It goes through the whole table, so only when the rules are not those of the last time."""
    rules = json.dumps([_cfg.VERSION, *(
        [str(path), _cfg._file_sig(path)] for path in (Path(_cfg.__file__), _cfg.PRICES_PATH, _cfg.USER_PRICES_PATH))])
    if conn.execute("SELECT 1 FROM meta WHERE k='normalized' AND v=?", (rules,)).fetchone():
        return
    for raw_model, raw_provider in conn.execute("SELECT DISTINCT model, provider FROM events").fetchall():
        norm = canonical_model(raw_model)
        true_prov = infer_provider(norm, fallback=raw_provider)
        if norm != raw_model or true_prov != raw_provider:
            conn.execute(
                "UPDATE events SET model=?, provider=?, dirty=1 WHERE model=? AND provider=?",
                (norm, true_prov, raw_model, raw_provider),
            )
    meta_set(conn, "normalized", rules)


def open_db(db_path=None):
    target = Path(db_path) if db_path else _cfg.DB_PATH
    conn = sqlite3.connect(str(target), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.create_function("tvshift", 1, tvshift, deterministic=True)
    conn.create_function("project_key", 1, project_key, deterministic=True)
    return conn


def meta_get(conn, key, default=None):
    row = conn.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
    return row["v"] if row else default


def meta_set(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO meta (k, v) VALUES (?, ?)", (key, str(value)))


def meta_json(conn, key):
    raw = meta_get(conn, key)
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def meta_set_json(conn, key, obj):
    meta_set(conn, key, json.dumps(obj, ensure_ascii=False))


def insert_events(conn, rows):
    rows = [r for r in rows if r[9]]  # no time: not a row, see make_event
    if rows:
        conn.executemany(INSERT_SQL, rows)


def insert_new_events(conn, rows):
    """For a copy of a call (a fork, a restored session): whoever had it first keeps it."""
    rows = [r for r in rows if r[9]]
    if rows:
        conn.executemany(INSERT_NEW_SQL, rows)


SECRET = re.compile(
    r"(?<![a-z0-9])sk-|ghp_|AKIA[A-Z0-9]{4,}|password\s*[:=]|-----BEGIN [A-Z0-9 ]*PRIVATE KEY", re.I | re.ASCII
)


def holds_secret(text):
    """Whether it looks as if it holds a key or a password."""
    return bool(SECRET.search(text)) or any(len(set(token)) >= 8 for token in re.findall(r"[A-Za-z0-9+/_-]{32,}", text))


def clip(text, limit=80):
    """One line of at most `limit` characters. Empty when the cut would leave a secret that no longer looks like one."""
    text = " ".join(str(text or "").split())
    return "" if holds_secret(text) and not holds_secret(text[:limit]) else text[:limit]


def upsert_sessions(conn, rows):
    """rows: (source, id, title, project). An empty field never wipes a known one."""
    cleaned = [(s, i, clip(t), p or "") for s, i, t, p in rows if i]
    if cleaned:
        conn.executemany(
            "INSERT INTO sessions (source, id, title, project) VALUES (?,?,?,?) "
            "ON CONFLICT(source, id) DO UPDATE SET "
            "title = CASE WHEN excluded.title <> '' THEN excluded.title ELSE title END, "
            "project = CASE WHEN excluded.project <> '' THEN excluded.project ELSE project END, "
            "dirty = " + state_of(waits("title") + " AND excluded.title = ''",
                                  waits("project") + " AND excluded.project = ''") + " "
            "WHERE (excluded.title <> '' AND excluded.title <> title) "
            "OR (excluded.project <> '' AND excluded.project <> project)",
            cleaned,
        )


def take_back(conn, column, where, params=()):
    """Empty the title or project of sessions, here and then at the hub."""
    other, = set(TAKEN_BACK) - {column}
    conn.execute("UPDATE sessions SET %s='', dirty=CASE WHEN %s THEN %d ELSE %d END WHERE %s<>'' AND %s" % (
        column, waits(other), BOTH_BACK, TAKEN_BACK[column], column, where), params)


def forget_released_names(conn):
    """Once: what may hold typed words is emptied, and the readers fill in what they trust. True when it was now."""
    if conn.execute("SELECT 1 FROM meta WHERE k='released_names'").fetchone():
        return False
    for column, sources in UNTRUSTED.items():
        take_back(conn, column, "source IN (%s)" % ",".join("?" * len(sources)), sources)
    conn.execute("INSERT INTO meta (k, v) VALUES ('released_names', '1')")
    return True


def keep_rows(conn):
    """From now on a DELETE of a call leaves the row behind, all zero and with calls=0.

    Readers drop rows and read them again, but the hub only ever adds: it has to be told what no longer counts.
    A row that is read again under its old id simply gets its numbers back.
    """
    conn.execute(
        "CREATE TEMP TRIGGER IF NOT EXISTS keep_rows BEFORE DELETE ON main.events BEGIN "
        "UPDATE events SET input=0, cache_read=0, cache_write=0, cache_write_1h=0, output=0, reported_cost=NULL, "
        "duration_ms=NULL, ttft_ms=NULL, calls=0, dirty=1 WHERE id=OLD.id AND calls<>0; "
        "SELECT RAISE(IGNORE); END")


def _sanitize_ms(value):
    if value is None:
        return None
    try:
        ms = int(round(float(value)))
    except (TypeError, ValueError, OverflowError):
        return None
    if ms <= 0 or ms > MAX_EVENT_DURATION_MS:
        return None
    return ms


def _count(value):
    """A token count as written, nothing being 0. Raises for what no counter can have."""
    number = int(value or 0)
    if not 0 <= number <= MAX_TOKENS or (isinstance(value, float) and number != value):
        raise ValueError("not a token count")
    return number


def amount(value):
    """A price as written, or None for anything that is none."""
    try:
        value = None if value is None else float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if value is not None and 0 <= value <= MAX_COST else None


def make_event(
    event_id,
    source,
    session,
    agent,
    provider,
    model,
    kind,
    ms,
    input_tokens,
    cache_read,
    cache_write,
    output,
    cache_write_1h=0,
    reported_cost=None,
    raw_model=None,
    fingerprint=None,
    duration_ms=None,
    ttft_ms=None,
):
    """Construct one row tuple for `events` in exact column order.

    Every reader's rows come through here. With a number no counter can have, or without a time, the row comes out with
    no time and no numbers, and `insert_events` leaves it out: that one row, not the run.
    """
    try:
        inp, cr, cw, out, cw1 = map(_count, (input_tokens, cache_read, cache_write, output, cache_write_1h))
        ms = int(ms or 0)
        if not 0 < ms < MAX_TIME_MS:
            raise ValueError("not a time")
    except (TypeError, ValueError, OverflowError):
        inp = cr = cw = out = cw1 = ms = 0
    cw1 = min(cw1, cw)
    raw = str(model if raw_model is None else raw_model).strip()
    fp = str(raw if fingerprint is None else fingerprint).strip() or raw
    canon = canonical_model(model or fp or raw)
    true_provider = infer_provider(canon, fallback=provider)
    rc = amount(reported_cost)
    dur = _sanitize_ms(duration_ms)
    ttft = _sanitize_ms(ttft_ms)
    if dur is not None and ttft is not None and ttft > dur:
        ttft = None
    return (
        event_id,
        source,
        session,
        agent,
        true_provider,
        canon,
        raw,
        fp,
        kind,
        ms,
        inp,
        cr,
        cw,
        cw1,
        out,
        rc,
        dur,
        ttft,
    )


SQLITE_WAIT = 0.5  # the most another tool's database is waited for; after that it is left for the next run


def _signature(path):
    """What would change if somebody wrote to the database while it was being copied."""
    found = []
    for name in (path, path + "-wal", path + "-journal"):
        try:
            st = os.stat(name)
            found.append((st.st_mtime_ns, st.st_size))
        except OSError:
            found.append(None)
    return found


# The private copy's folder, and the process that made it: what a killed run left is told apart by it. Every copy is `copy.db`.
COPY_PREFIX = "tally_db_%d_"
COPY_FILE = re.compile(r"copy\.db(\.tmp)?(-wal|-shm|-journal)?")


def _alive(pid):
    if os.name == "nt":  # os.kill would interrupt it there
        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x1000, False, pid)
        if handle:
            kernel.CloseHandle(handle)
        return bool(handle) or kernel.GetLastError() == 5  # not ours to open
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (OSError, OverflowError):
        return True
    return True


def sweep_copies():
    """Remove the copies of other tools' databases that runs no longer alive have left in the temporary folder."""
    try:
        found = list(os.scandir(tempfile.gettempdir()))
    except OSError:
        return
    for entry in found:
        made = re.fullmatch(r"tally_db_(\d+)_.*", entry.name)
        if made and entry.is_dir(follow_symlinks=False) and not _alive(int(made[1])):
            try:
                left = os.listdir(entry.path)
                if all(map(COPY_FILE.fullmatch, left)):  # with anything else in it, it is not one of ours
                    for name in left:
                        os.unlink(os.path.join(entry.path, name))
                    os.rmdir(entry.path)
            except OSError:
                pass


def _clonefile():
    """macOS copies a file on APFS without writing its bytes again."""
    try:
        call = ctypes.CDLL(None, use_errno=True).clonefile
    except (OSError, AttributeError, TypeError):
        return None
    call.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32)
    return call


_CLONE = _clonefile()


def _copy_file(source, target):
    if not (_CLONE and _CLONE(os.fsencode(source), os.fsencode(target), 0) == 0):
        shutil.copyfile(source, target)
    os.chmod(target, 0o600)


class _Copy(sqlite3.Connection):
    """A private copy of a database, thrown away with its connection."""

    folder = ""

    def close(self):
        super().close()
        shutil.rmtree(self.folder, ignore_errors=True)


def _open_copy(path, wait):
    """The files are copied as they are: SQLite never touches the other tool's folder and takes no lock there."""
    deadline = time.monotonic() + wait
    while True:
        folder = tempfile.mkdtemp(prefix=COPY_PREFIX % os.getpid())
        target = os.path.join(folder, "copy.db")
        before = _signature(path)
        try:
            _copy_file(path, target)
            for end in ("-wal", "-journal"):
                if os.path.exists(path + end) and os.path.getsize(path + end):
                    _copy_file(path + end, target + end)
            if _signature(path) == before:
                conn = sqlite3.connect(target, timeout=wait, factory=_Copy)
                conn.folder = folder
                weakref.finalize(conn, shutil.rmtree, folder, True)
                return conn
        except OSError as e:
            if before[0] is None or not isinstance(e, FileNotFoundError):
                shutil.rmtree(folder, ignore_errors=True)
                raise sqlite3.OperationalError("unable to copy the database: %s" % type(e).__name__) from e
        shutil.rmtree(folder, ignore_errors=True)
        if time.monotonic() >= deadline:
            raise sqlite3.OperationalError("the database is being written to")
        time.sleep(0.05)


def _open_ro(path, timeout):
    """Open another tool's database without making a file in its folder.

    While its owner runs, the log and the index beside it are there, and an ordinary read-only open makes nothing. A
    tool that has quit leaves neither, and SQLite would make them again even to read: a private copy is read instead.
    """
    path = os.path.realpath(path)
    wait = min(timeout, SQLITE_WAIT)
    try:
        running = os.path.getsize(path + "-wal") > 0 and os.path.exists(path + "-shm")
    except OSError:
        running = False
    if running:
        conn = sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True, timeout=wait)
        try:
            conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            return conn
        except sqlite3.OperationalError as e:
            conn.close()
            if "locked" in str(e) or "busy" in str(e):
                raise
        except sqlite3.Error:
            conn.close()
            raise
    return _open_copy(path, wait)


def readonly_sqlite(path, timeout=5):
    """Another tool's database, to be read only. Tally's own are opened with `open_db`."""
    conn = _open_ro(path, timeout)
    # Another tool's text may hold bytes that are no UTF-8, or half a character from a JSON escape. They are replaced:
    # the default raises, and one such value would stop all that is read from the database.
    conn.text_factory = lambda raw: raw.decode("utf-8", "replace")
    conn.row_factory = sqlite3.Row
    return conn


def copy_sqlite_safe(src_path, dst_path, timeout=5):
    """Create a WAL-consistent snapshot of a live SQLite DB using SQLite's backup() API."""
    src_path = Path(src_path)
    dst_path = Path(dst_path)
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dst_path.with_name(dst_path.name + ".tmp")
    src = _open_ro(src_path, timeout)
    dst = None
    try:
        dst = sqlite3.connect(str(tmp_path), timeout=timeout)
        src.backup(dst)
    finally:
        if dst is not None:
            dst.close()
        src.close()
    os.replace(tmp_path, dst_path)
    return dst_path
