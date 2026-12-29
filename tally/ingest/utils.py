"""Shared ingestion utilities."""

import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

from ..db import MAX_TIME_MS, MAX_TOKENS, _count, amount, insert_events

DSBOT_TEMP_MARKERS = (
    "dsb-cc-",
    "dsb-probe-",
    "dsb-real-",
    "dsb-rec-",
    "dsb-macframe.",
    ".dsh-test-",
    "/T/dsb-",
    "/tmp/dsb-",
)

ROLLOUT_TS_RE = re.compile(r"rollout-(\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2})")
_WIN_DRIVE_URI_RE = re.compile(r"^/([A-Za-z]:[/\\])")
_EPOCH_RE = re.compile(r"\d{9,}(\.\d+)?")  # seconds or milliseconds; eight digits are a date

_VSCODE_EDITORS = (
    "Code",
    "Code - Insiders",
    "VSCodium",
    "Cursor",
    "Windsurf",
    "Trae",
    "Positron",
    "Antigravity",
    "Code - OSS",
    "VSCodium - Insiders",
    "Trae CN",
    "Kiro",
)


def iso_ms(value):
    if not value:
        return 0
    if isinstance(value, str) and _EPOCH_RE.fullmatch(value):
        value = float(value)
    if isinstance(value, (int, float)):
        try:
            return int(value if value > 10**11 else value * 1000)
        except (ValueError, OverflowError):  # not a number, or endless
            return 0
    try:
        when = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return 0
    if not when.tzinfo:  # as SQLite writes CURRENT_TIMESTAMP, which is UTC
        when = when.replace(tzinfo=dt.timezone.utc)
    return int(when.timestamp() * 1000)


def has_numbers(event):
    """Whether a row of `events` counts anything. The hub takes one that does not as taken back (`hub.calls_in`)."""
    return any(event[10:13]) or event[14] > 0 or bool(event[15])


class LineScan:
    """Stream the complete lines appended to `path` since `state`, one at a time.

    An unfinished last line stays unread until its newline arrives, and a log of any size never sits in memory. A file
    that was rewritten is read from the start with `reset` true: it shrank, or it changed without changing size (an
    appended log always grows), or the first or the last bytes read are not as they were. Nothing else is read to find
    that out, so a rewrite that leaves both in place and also makes the file longer goes unnoticed, as does one that
    keeps the old modification time. Save `mark` with the state afterwards.
    """

    HEAD = 4096
    TAIL = 128

    def __init__(self, path, state):
        self.path = path
        st = path.stat()
        self.offset = state["offset"]
        self.mtime, self.size = st.st_mtime_ns, st.st_size
        self.head, self.tail = state.get("head"), state.get("tail")
        self.reset = st.st_size < self.offset or (
            self.mtime != state.get("mtime") and (st.st_size == state.get("size") or not self._same_file()))
        if self.reset:
            self.offset, self.head, self.tail = 0, None, None
        self.changed = self.reset or st.st_size > self.offset

    def _same_file(self):
        if not self.offset or not self.tail:
            return True
        with open(self.path, "rb") as handle:
            for start, (size, digest) in ((self.offset - self.tail[0], self.tail), (0, self.head or (0, None))):
                handle.seek(start)
                if size and self._digest(handle.read(size)) != digest:
                    return False
        return True

    @staticmethod
    def _digest(raw):
        return hashlib.blake2b(raw, digest_size=8).hexdigest()

    @property
    def mark(self):
        return {"offset": self.offset, "head": self.head, "tail": self.tail, "mtime": self.mtime, "size": self.size}

    def __iter__(self):
        if not self.changed:
            return
        last = b""
        try:
            with open(self.path, "rb") as handle:
                handle.seek(self.offset)
                for raw in handle:
                    if not raw.endswith(b"\n"):
                        return
                    self.offset += len(raw)
                    last = raw
                    yield raw
        finally:
            if last:
                last = last[-self.TAIL:]
                self.tail = [len(last), self._digest(last)]
                size = min(self.HEAD, self.offset)
                if not self.head or self.head[0] < size:
                    with open(self.path, "rb") as handle:
                        self.head = [size, self._digest(handle.read(size))]


class Pace:
    """When a reader of many logs commits: as soon as there is a call to be seen, and from then on once a second. Not after each
    file, for there may be thousands, nor after so many of them: a hundred can be a gigabyte. Only between two files, with
    everything that has to be known to go on from there."""

    EVERY = 1.0
    clock = staticmethod(time.monotonic)

    def __init__(self):
        self.last, self.shown = self.clock(), False

    def due(self, found):
        """found: whether the file that was just read had any call."""
        now = self.clock()
        if not (found and not self.shown) and now - self.last < self.EVERY:
            return False
        self.last, self.shown = now, self.shown or bool(found)
        return True


def open_log(path, state, fresh):
    """(state, lines) to go on with `path`: what was carried over, or `fresh` when it is new or was rewritten.

    Save `dict(state, **lines.mark)` afterwards.
    """
    state = state or dict(fresh, offset=0)
    lines = LineScan(path, state)
    if lines.reset:
        state = dict(fresh, offset=0)
    return state, lines


def json_object(raw):
    """The JSON object in `raw`, or None for anything else."""
    try:
        obj = json.loads(raw)
    except (ValueError, RecursionError):  # no JSON, or nested deeper than it can be read
        return None
    return obj if isinstance(obj, dict) else None


def count(value):
    """A token count as written, 0 for anything that is not a plain non-negative number."""
    return value if type(value) is int and value > 0 else 0


def garbled(usage, keys):
    """Whether one of these token fields holds what no counter can have: such a row is not counted at all."""
    return any(not (v is None or isinstance(v, int) and 0 <= v <= MAX_TOKENS) for v in map(usage.get, keys))


# A log that is one JSON document is read whole, so there is a limit. What was counted from a larger one stays.
MAX_JSON_BYTES = 64 * 1024 * 1024

# What a number that is not one raises, in int() or in a place that expects a dict: the row is left out, no other.
BAD_ROW = (TypeError, ValueError, OverflowError, AttributeError)


class BadRecord(ValueError):
    """What a check of a log's record raises. Only the functions below raise it: any other error is a fault of Tally's."""


@contextlib.contextmanager
def one_record(conn, source):
    """Around the reading of one complete record, before anything is added up or remembered for it: what a check finds
    that no tool can have leaves out that record alone, and is counted for the log (see `ensure_fresh`). Every other
    error goes on: the whole reader is taken back, reported as failed and read again, so nothing is lost to a fault."""
    try:
        yield
    except BadRecord:
        conn.execute("INSERT INTO meta (k, v) VALUES (?, 1) ON CONFLICT(k) DO UPDATE SET v = v + 1",
                     ("bad_records:" + source,))


def token_count(value):
    """A token count as written: nothing is 0, and what no counter can have ("n/a", -1, 1.5, 10**13) is a bad record."""
    try:
        return _count(value)
    except (TypeError, ValueError, OverflowError):
        raise BadRecord("not a token count") from None


def stated_total(value):
    """A record's total of its own counters, which only says how to read them: one that is no count says nothing."""
    try:
        return _count(value)
    except (TypeError, ValueError, OverflowError):
        return 0


def whole(value):
    """A whole number that is no token count, such as a time in milliseconds."""
    try:
        return int(value or 0)
    except (TypeError, ValueError, OverflowError):
        raise BadRecord("not a number") from None


def moment(value):
    """A record's time in ms, 0 where it states none. One no call can have is a bad record."""
    ms = iso_ms(value)
    if not 0 <= ms < MAX_TIME_MS:
        raise BadRecord("not a time")
    return ms


def timed(event):
    """A row of `db.make_event` that is one: without a time or with a number it cannot have, the record is bad."""
    if not event[9]:
        raise BadRecord("not a call")
    return event


def nested(value):
    """An object inside a record: None (also: not there) is an empty one, anything else but an object is a bad record."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise BadRecord("not an object")
    return value


def text_of(value):
    """A name or an id, written as text or as a number. "" for what is neither: an object, a list, text with half a
    character in it that no database takes."""
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return ""
        return value
    return str(value) if isinstance(value, (int, float)) and value else ""


def name_of(value):
    """`text_of` for what says whose call it is: something there that is no name makes the record bad."""
    name = text_of(value)
    if value and not name:
        raise BadRecord("not a name")
    return name


def read_json(path):
    """The JSON document in `path`, or None when the file is over the limit."""
    if path.stat().st_size > MAX_JSON_BYTES:
        return None
    return json.loads(path.read_text(encoding="utf-8", errors="ignore"))


def number(value):
    """A token count from a log: 0 when absent or negative. Raises one of `BAD_ROW` for anything that is no count."""
    value = int(value or 0)
    if value >= 2**53:
        raise ValueError("not a token count")
    return max(0, value)


def beyond(total, counted, at_most=None):
    """What a session total (input, cache_read, cache_write, output) holds beyond the single calls counted for it.

    Never more than the two differ by in all, so what they put into different columns is not counted twice.
    """
    left = [max(0, t - c) for t, c in zip(total, counted)]
    cap = max(0, sum(total) - sum(counted))
    excess = sum(left) - (cap if at_most is None else min(cap, at_most))
    for i, value in enumerate(left):
        cut = min(value, max(0, excess))
        left[i] -= cut
        excess -= cut
    return left


def one_call(conn, source, session, entry, ms):
    """The id of the call a log calls `entry`, made at `ms`: the same in the file of a session and in that of its fork,
    so it does not matter which one a machine reads first. Which session it counts for says the `session` column.

    Up to 2.4.2 the id was `source:session:entry`, and a fork counted again: those rows are taken back.
    """
    if 0 < ms < MAX_TIME_MS:  # else it is no time, and the row will be none
        conn.execute("DELETE FROM events WHERE time=? AND +source=? AND id = source || ':' || session || ':' || ?",
                     (ms, source, entry))  # +source: look the moment up, not every call of the tool
    return "%s:%s:%d" % (source, entry, ms)


def insert_unless_elsewhere(conn, rows):
    """Like `insert_events`, but a call that another session counts stays with that one."""
    insert_events(conn, [r for r in rows if not conn.execute(
        "SELECT 1 FROM events WHERE id=? AND session<>? AND calls>0", (r[0], r[2])).fetchone()])


def call_key(prefix, ms, numbers, seen):
    """The id of a call its log does not name: its own time (0: none) and numbers, never the row it stands in."""
    key = "%s:%s:%s" % (prefix, ms or "", ".".join(map(str, numbers)))
    seen[key] = n = seen.get(key, 0) + 1
    return key if n == 1 else "%s#%d" % (key, n)


def count_session(conn, prefix, total, cost, row, turns, unnamed):
    """Count one session of a tool that keeps a running total and, sometimes, its single calls (droid, vibe).

    total: (input, cache_read, cache_write, output) as the tool states it, or None; cost: its price for the whole
    session, or None; row(*numbers) makes the session's one row `prefix:session`. turns: the rows of its single calls;
    unnamed: {id: own time} of those with a `call_key`.

    Calls that make up the total (in each kind of token, or more) count one by one, at their own time and model. The
    price stands whole on the last of them and the others cost nothing: it is neither divided nor added to. Where calls
    are missing the session is one row with the total: machines that hold different parts of it send the same id. Going
    from one form to the other takes the other rows back. Where there never was a total the calls count one by one, and
    none is taken back for being gone from the log.
    Limit: of two machines, one that has all the calls and one that does not count the session twice at the hub, until
    the second one's copy is complete or gone.
    """
    session_id, span = prefix + ":session", (prefix + ":", prefix + ";")
    # Rows with a number no counter can have are none (db.make_event): such a total takes no single call back.
    turns = [turn for turn in turns if turn[9]]
    if total and not row(*total)[9]:
        total = None
    cost = amount(cost)
    have = {r[0]: r[1:] for r in conn.execute(
        "SELECT id, time, input, cache_read, cache_write, output, reported_cost FROM events "
        "WHERE id>=? AND id<? AND calls>0", span)}
    kept = have.get(session_id)
    if cost is None:  # a price the tool no longer states stays
        said = [r[5] for r in have.values() if r[5] is not None]
        cost = sum(said) if said else None
    stated = total or (kept and tuple(kept[1:5]))
    if stated:
        summed = tuple(sum(turn[i] for turn in turns) for i in (10, 11, 12, 14))
        if turns and all(got >= want for got, want in zip(summed, stated)):
            prices = [None if cost is None else 0.0] * (len(turns) - 1) + [cost]
            rows = [(*turn[:15], price, *turn[16:]) for turn, price in zip(turns, prices)]
        elif total or sum(summed) > sum(stated):
            made = row(*max(stated, summed, key=sum))
            rows = [(*made[:15], cost, *made[16:])]
        else:
            return  # the total that was there stays as it is
        now = {r[0] for r in rows}
        conn.executemany("DELETE FROM events WHERE id=?", [(key,) for key in have if key not in now])
        insert_events(conn, rows)
        return
    gone = [key for key in have if key not in {turn[0] for turn in turns}]
    still = {turn[9] for turn in turns if turn[0] in have}  # moments at which a call is known already: more are new
    for turn in turns:
        if turn[0] in have or turn[0] not in unnamed:
            continue
        # A new id where an old one vanished is the same call under another id: up to 2.4.2 it was its row, and a
        # correction changes the numbers. Only a time of its own tells a correction from a new call.
        numbers, timed = (turn[10], turn[11], turn[12], turn[14]), unnamed[turn[0]]
        same = ([k for k in gone if (have[k][0], tuple(have[k][1:5])) == (turn[9], numbers)]
                or [k for k in gone if (have[k][0] == turn[9] and turn[9] not in still if timed
                                        else tuple(have[k][1:5]) == numbers)])
        if same:
            conn.execute("DELETE FROM events WHERE id=?", (same[0],))
            gone.remove(same[0])
    insert_events(conn, [(*t[:15], have[t[0]][5], *t[16:]) if t[0] in have else t for t in turns])


def take_back_renamed(conn, rows, own=None):
    """rows: the calls of a log read from its start. A call new among them, where the same session counts another id
    with the same time and numbers that the log no longer shows, is that one under another id: the log has given it an
    id since, or Tally knows it another way than before. Nothing else is taken back for being gone from a log.

    own(id): whether an id holds the log's own name of its entry. Two that do are two calls, whatever else is alike."""
    shown = {r[0] for r in rows}
    for r in rows:
        if conn.execute("SELECT 1 FROM events WHERE id=? AND calls>0", (r[0],)).fetchone():
            continue
        old = conn.execute(
            "SELECT id FROM events WHERE time=? AND +source=? AND +session=? AND input=? AND cache_read=? "
            "AND cache_write=? AND output=? AND calls>0", (r[9], r[1], r[2], r[10], r[11], r[12], r[14])).fetchall()
        gone = [key for (key,) in old if key not in shown and not (own and own(r[0]) and own(key))]
        if gone:
            conn.execute("DELETE FROM events WHERE id=?", (gone[0],))


def parse_file_uri(uri):
    """Convert a `file:///...` URI (POSIX or Windows) or plain path to a clean local path."""
    raw = (uri or "").strip()
    if not raw:
        return ""
    if raw.startswith("file://"):
        try:
            parsed = urlparse(raw)
        except ValueError:  # brackets that hold no address: no project then
            return ""
        path = unquote(parsed.path or "")
        if _WIN_DRIVE_URI_RE.match(path):
            path = path[1:]
        elif parsed.netloc and parsed.netloc not in ("localhost", "127.0.0.1"):
            path = "//" + parsed.netloc + path
        return path.rstrip("/\\") or "/"
    cleaned = raw.rstrip("/\\")
    if len(cleaned) == 2 and cleaned[1] == ":":
        return cleaned + "/"
    return cleaned or "/"


def is_dsbot_temp_dir(path_str):
    """Return True for DS Bot automated sub-runs / test harnesses, NEVER normal DS Bot dev dirs."""
    if not path_str:
        return False
    s = str(path_str).replace("\\", "/")
    for marker in DSBOT_TEMP_MARKERS:
        if marker in s:
            return True
    return False


def dedupe_paths(paths):
    """Deduplicate Path-like items by resolved realpath while preserving order."""
    out = []
    seen = set()
    for item in paths:
        if not item:
            continue
        p = Path(item).expanduser()
        try:
            key = str(p.resolve()) if p.exists() else os.path.abspath(str(p))
        except OSError:
            key = os.path.abspath(str(p))
        if sys.platform == "win32":
            key = key.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(p)
    return out


def env_paths(var_name, split_comma=False):
    """Parse an environment variable containing one or more filesystem paths."""
    raw = (os.environ.get(var_name) or "").strip()
    if not raw:
        return []
    parts = [raw]
    if os.pathsep in raw:
        parts = [p for chunk in parts for p in chunk.split(os.pathsep)]
    if split_comma:
        parts = [p for chunk in parts for p in chunk.split(",")]
    return dedupe_paths(p.strip() for p in parts if p.strip())


def t3_userdata_dirs(home):
    """T3 Code's own data folders on this machine."""
    dirs = env_paths("T3_USERDATA_DIR") + [Path(home) / ".t3/userdata"]
    appdata = (os.environ.get("APPDATA") or "").strip()
    if appdata:
        dirs.append(Path(appdata).expanduser() / "t3/userdata")
    return dedupe_paths(dirs)


def openbot_account_paths(home, pattern):
    """Matches of `pattern` inside every login account's own folder that OpenBot keeps. Accounts come and go."""
    bases = [xdg_config_home(home) / "OpenBot", Path(home) / "Library/Application Support/OpenBot"]
    return dedupe_paths(p for base in bases for p in sorted(base.glob("provider-accounts/*/" + pattern)))


def xdg_data_home(home=None):
    base = Path(home) if home else Path.home()
    env = (os.environ.get("XDG_DATA_HOME") or "").strip()
    return Path(env).expanduser() if env else (base / ".local/share")


def xdg_config_home(home=None):
    base = Path(home) if home else Path.home()
    env = (os.environ.get("XDG_CONFIG_HOME") or "").strip()
    return Path(env).expanduser() if env else (base / ".config")


def platform_data_candidates(rel_path, home=None):
    """Return cross-platform candidate paths for an app data file/dir (XDG, POSIX, Windows)."""
    base = Path(home) if home else Path.home()
    candidates = [
        xdg_data_home(base) / rel_path,
        base / ".local/share" / rel_path,
    ]
    for win_var in ("LOCALAPPDATA", "APPDATA"):
        val = (os.environ.get(win_var) or "").strip()
        if val:
            candidates.append(Path(val).expanduser() / rel_path)
    if sys.platform == "darwin":
        candidates.append(base / "Library/Application Support" / rel_path)
    return dedupe_paths(candidates)


def vscode_global_storage_dirs(home=None):
    """Discover VS Code & fork `User/globalStorage` directories on macOS, Linux, and Windows."""
    base = Path(home) if home else Path.home()
    candidates = []
    # macOS desktop editors
    mac_root = base / "Library/Application Support"
    for app in _VSCODE_EDITORS:
        candidates.append(mac_root / app / "User/globalStorage")
    # Linux / XDG desktop editors
    for cfg_root in dedupe_paths([xdg_config_home(base), base / ".config"]):
        for app in _VSCODE_EDITORS:
            candidates.append(cfg_root / app / "User/globalStorage")
    # Remote SSH / WSL server globalStorage
    for srv in (
        ".vscode-server", ".vscode-server-insiders", ".vscode-server-oss", ".vscodium-server", ".vscode-remote",
        ".cursor-server", ".windsurf-server", ".trae-server",
    ):
        candidates.append(base / srv / "data/User/globalStorage")
    # Windows %APPDATA%
    appdata = (os.environ.get("APPDATA") or "").strip()
    if appdata:
        ap = Path(appdata).expanduser()
        for app in _VSCODE_EDITORS:
            candidates.append(ap / app / "User/globalStorage")
    return dedupe_paths(candidates)


def file_signature(path):
    """Return [mtime_ns, size] for a path (plus -wal if SQLite WAL exists)."""
    p = Path(path)
    st = p.stat()
    sig = [int(st.st_mtime_ns), int(st.st_size)]
    wal = p.with_name(p.name + "-wal")
    if wal.exists():
        try:
            wst = wal.stat()
            sig.extend([int(wst.st_mtime_ns), int(wst.st_size)])
        except OSError:
            pass
    return sig


def rollout_sort_key(path):
    """Sort Codex rollout files chronologically by embedded timestamp, not directory path."""
    name = Path(path).name
    m = ROLLOUT_TS_RE.search(name)
    ts = m.group(1) if m else ""
    return (ts, name, str(path))
