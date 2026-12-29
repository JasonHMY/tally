"""Tally receiver. Only the trusted local proxy may connect to the socket."""

import datetime as dt
import errno
import gzip
import hashlib
import io
import json
import os
import re
import select
import signal
import socket
import socketserver
import stat
import sys
import threading
import time
import zlib
from collections import OrderedDict
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import cast
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from . import analytics, config, db, limits
from .analytics import HOUR_MS
from .http_server import MIME, compact, resolve_static, tag_of
from .ingest import DAILY_SOURCES, known_tools
from .ingest.utils import iso_ms

HOME_ZONE, OWN = config.HUB["timezone"], config.HUB["own"]
MB = 1024 * 1024
PUSH_LIMIT = 4 * MB
UNPACKED_LIMIT = 32 * MB
MONTH_LIMIT = 64 * MB
MONTH_UNPACKED = 1024 * MB
LINE_LIMIT = 4096
CHUNK_SIZE = 2000
HOLD = 20  # seconds an answer is used though new calls have come: machines may send every half minute
EVENT_STRINGS = ((1, 300), (1, 40), (0, 200), (1, 60), (1, 40), (1, 120), (0, 200), (0, 200), (1, 20))
DAILY_FIELDS = {"day", "provider", "model", "kind", "calls", "input_tokens", "output_tokens",
                "cache_read_tokens", "cache_write_tokens", "cost_micros"}

UPSERT = db.upsert_sql(("device", "calls"), dirty=0)
# The writes that change what an answer shows. A heartbeat only moves "last seen", which the overview alone shows.
WATCHED = (
    ("data", "INSERT ON events", ""), ("data", "UPDATE ON events", ""), ("data", "INSERT ON sessions", ""),
    ("data", "UPDATE ON sessions", "WHEN old.title<>new.title OR old.project<>new.project"),
    ("data", "INSERT ON meta", "WHEN substr(new.k, 1, instr(new.k, ':')) NOT IN ('import:', 'sent:', 'copies:', 'made:')"),
    ("seen", "INSERT ON devices", ""), ("seen", "UPDATE ON devices", ""),
)


# All a call is picked and priced by: the calls are put in the order of their cost from this index alone.
PRICED_BY = "time, model, raw_model, agent, kind, calls, input, cache_read, cache_write, cache_write_1h, output, reported_cost, device"


# Versions from 2.5 on keep the other copies (`held`) up to date, and their statement of the hours has the column for
# two prices of the cache, whatever the prices are. Every version writes its own statement when it takes a database
# over, so one without this says that an older version ran last. A change of `held` that older versions get wrong needs
# another mark.
KEEPS_HELD = "THEN -1-("


def log_failure(exc):
    tb = exc.__traceback__
    while tb.tb_next:
        tb = tb.tb_next
    print("%s %s:%d" % (type(exc).__name__, tb.tb_frame.f_code.co_name, tb.tb_lineno), file=sys.stderr)


def hourly_sql():
    """The rows of one hour. It says by which prompt sizes they are apart, so it follows the price list."""
    hour = "time / %d * %d" % (HOUR_MS, HOUR_MS)
    within = [ms for ms in config.change_moments() if ms % HOUR_MS]  # a price that changes within an hour cuts it in two
    if within:
        hour = "max(%s, CASE %sELSE 0 END)" % (hour, "".join("WHEN time >= %d THEN %d " % (ms, ms) for ms in reversed(within)))
    return analytics.group_sql(
        (hour + " AS time", "device", "source", "session", "agent", "provider",
         "model", "raw_model", "fingerprint", "kind", analytics.BRACKET_SQL + " AS bracket"),
        "time >= ? AND time < ?", detail=True, priced=False,  # time and raw_model are enough to price them later
    )


def refresh_hours(conn, hours):
    sql = "INSERT INTO hourly " + hourly_sql()
    for start in hours:
        conn.execute("DELETE FROM hourly WHERE time>=? AND time<?", (start, start + HOUR_MS))
        conn.execute(sql, (start, start + HOUR_MS))


def init_storage():
    db.init_db(keep=True)
    with closing(db.open_db()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        timezone = db.meta_json(conn, "timezone")
        if timezone is None:
            timezone = config.zone_id() if config.USER_CONFIG_PATH.exists() else HOME_ZONE
            db.meta_set_json(conn, "timezone", timezone)
        prices = db.meta_json(conn, "prices")
        if prices is None:
            prices = config.price_overrides() or {}
            db.meta_set_json(conn, "prices", prices)
        config.CONFIG["timezone"] = timezone
        config.CONFIG["refresh"] = db.meta_json(conn, "refresh")
        config.CONFIG["collected"] = True
        config.use_hub_prices(prices)
        # The other copies of a call that several machines have: what each of them said last.
        conn.execute("CREATE TABLE IF NOT EXISTS held (id TEXT, device TEXT, row TEXT, PRIMARY KEY (id, device)) WITHOUT ROWID")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_events_priced ON events(%s)" % PRICED_BY)
        if db.forget_released_names(conn):  # every machine is asked for all it has, and so for the names it trusts
            conn.execute("DELETE FROM meta WHERE k GLOB 'copies:*'")
        sql = hourly_sql()
        conn.execute("CREATE TABLE IF NOT EXISTS hourly AS " + sql, (0, 0))
        conn.execute("CREATE INDEX IF NOT EXISTS idx_hourly_time ON hourly(time)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_hourly_model ON hourly(model)")  # see analytics.HOURLY_MODELS_SQL
        built = db.meta_get(conn, "hourly_sql") or ""
        if built != sql or not conn.execute("SELECT 1 FROM hourly LIMIT 1").fetchone():  # other prices, or no sums
            hours = conn.execute("SELECT DISTINCT time / ? * ? FROM events", (HOUR_MS, HOUR_MS))
            refresh_hours(conn, (row[0] for row in hours))
        if KEEPS_HELD not in built:
            # Another version ran since, which may not have kept the other copies up to date. Everybody is asked for all.
            conn.execute("DELETE FROM held")
            # The files are read again too. Of the daily ones that it took it did not write down when they were made.
            conn.execute("DELETE FROM meta WHERE k GLOB 'copies:*' OR k GLOB 'import:*' OR k GLOB 'made:*'")
            for source in DAILY_SOURCES:
                db.meta_set_json(conn, "made:" + source, {"": time.time_ns() // 10**6})
        db.meta_set(conn, "hourly_sql", sql)


def size(row):
    return sum(row[10:13]) + row[14]


def shown_as(device, row):
    """A whole account is nobody's machine. But what the server's own files say, others may have written: it stays the server's."""
    return "account" if row[1] in config.ACCOUNT_SOURCES and device != OWN else device


def store_event(conn, row, device, calls):
    """A call counts once: the fullest of what each machine said of it last, of equals the one that counted before, and
    of others the earliest. So a machine that finds another time for a call which several have does not take it from its owner.
    `held` has the copies that do not count. Of a whole account it has all, as `events` does not say whose the one is."""
    key, whole = row[0], shown_as(device, row) == "account"
    known = conn.execute("SELECT %s, device, calls FROM events WHERE id=?" % db.EVENT_COLUMNS, (key,)).fetchone()
    owner, now = (known["device"], list(known)[:-2]) if known else (device, None)
    held = {name: json.loads(kept) for name, kept in conn.execute("SELECT device, row FROM held WHERE id=?", (key,))} if known else {}
    copies = dict(held)
    if known and known["calls"] and not (owner == "account" and any(shown_as(name, copy[0]) == owner for name, copy in held.items())):
        copies[owner] = [now, known["calls"]]
    # Kept from before it was known who said it: until a machine says as much, or has the call under another id.
    if whole and "account" in copies and (not calls or size(row) >= size(copies["account"][0])):
        del copies["account"]
    copies.pop(device, None)
    if calls:
        copies[device] = [row, calls]

    def rank(name):
        copy = copies[name][0]
        account = shown_as(name, copy) == "account"  # it is not the server's to change, and its calls may have a cost alone
        counted = name == owner or account and name in held and held[name][0] == now
        return account, size(copy), account and copy[15] or 0, counted, -copy[9], copy == now, name  # or else the order of the rows says
    best = max(copies, key=rank, default=None)
    row, calls = copies[best] if best else (row, 0)  # the zeros change nothing if it is a copy that did not count
    shown = shown_as(best or device, row)
    if best and shown != owner:
        conn.execute("UPDATE events SET device=? WHERE id=?", (shown, key))
    conn.execute(UPSERT, (*row, shown, calls))
    if shown != "account":
        copies.pop(best, None)
    for name in held.keys() | copies.keys():
        if name not in copies:
            conn.execute("DELETE FROM held WHERE id=? AND device=?", (key, name))
        elif copies[name] != held.get(name):
            conn.execute("INSERT OR REPLACE INTO held VALUES (?, ?, ?)", (key, name, json.dumps(copies[name])))


def store_events(conn, rows, device):
    # Only actual inserts and changes fire these triggers. Moving a call affects both hours.
    touched = set()
    conn.create_function("touch_hour", 1, lambda ms: touched.add(ms // HOUR_MS * HOUR_MS))
    conn.execute("CREATE TEMP TRIGGER added AFTER INSERT ON events BEGIN SELECT touch_hour(new.time); END")
    conn.execute("CREATE TEMP TRIGGER changed AFTER UPDATE ON events BEGIN "
                 "SELECT touch_hour(old.time), touch_hour(new.time); END")
    for row, calls in rows:
        store_event(conn, row, device, calls)
    refresh_hours(conn, sorted(touched))
    if touched and min(touched) < time.time() * 1000 - analytics.DAY_MS:
        db.meta_set(conn, "older", time.time_ns())  # the widgets' sums of older days no longer hold


def mark_seen(conn, device, ms):
    conn.execute("INSERT INTO devices(id, seen) VALUES (?, ?) ON CONFLICT(id) DO UPDATE "
                 "SET seen=excluded.seen WHERE seen<>excluded.seen", (device, ms))


def integer(value, low=0, high=10**12):
    return type(value) is int and low <= value <= high


def text_field(value, low, high):
    return isinstance(value, str) and low <= len(value) <= high and not re.search(r"[\ud800-\udfff]", value)


def valid_event(row, now):
    if not isinstance(row, list) or len(row) != 18:
        return False
    if not all(text_field(row[i], *limits) for i, limits in enumerate(EVENT_STRINGS)):
        return False
    cost = row[15]
    return (
        re.fullmatch("[a-z0-9_]+", row[1]) is not None
        and integer(row[9], 1672531200000, now + 86_400_000)
        and all(integer(v) for v in row[10:15]) and row[13] <= row[12]
        and (cost is None or (type(cost) in (int, float) and 0 <= cost <= 10**6))
        and all(v is None or integer(v, 1, db.MAX_EVENT_DURATION_MS) for v in row[16:])
    )


def calls_in(row):
    return int(any(row[10:13]) or row[14] > 0 or bool(row[15]))  # all zero: taken back, see db.keep_rows


def valid_session(row):
    return (isinstance(row, list) and len(row) == 4
            and all(text_field(v, 0, limit) for v, limit in zip(row, (40, 200, 80, 500))))


def known_limits(conn):
    rows = conn.execute("SELECT v FROM meta WHERE k GLOB 'limits:*'").fetchall()
    return limits.merge([plan for (kept,) in rows for plan in json.loads(kept)])


def store_push(conn, body, sent=None, digest=""):
    """sent: the sender's number of the request, one more than the last that was taken. The answer says which that was, and
    names what is kept here: under another name, the machine sends all it has once more. A request that is not newer comes
    late and says nothing any more, unless it is the last one again.
    What is wrong with the request as a whole is told apart from a bad record (ValueError): no record is at fault, and the
    sender keeps them all."""
    if not isinstance(body, dict):
        raise ValueError
    if type(body.get("v")) is int and body["v"] != 1:  # first: another version may have another shape
        return {"error": "Conflict", "reason": "version"}
    if body.keys() - {"limits"} != {"v", "device", "events", "sessions"}:
        raise ValueError
    device, events, sessions = body["device"], body["events"], body["sessions"]
    if not integer(body["v"], 1, 1) or not isinstance(device, str):
        raise ValueError
    if device not in config.SENDERS:
        return {"error": "Conflict", "reason": "device"}
    if not all(isinstance(items, list) and len(items) <= 5000 for items in (events, sessions)):
        raise ValueError
    now = time.time_ns() // 10**6
    if not all(valid_event(row, now) for row in events) or not all(map(valid_session, sessions)):
        raise ValueError
    ack = {"ok": True, "events": len(events), "sessions": len(sessions)}
    last, content, after = db.meta_json(conn, "sent:" + device) or (0, "", 0)
    if sent is not None:
        copies = db.meta_get(conn, "copies:" + device)
        if not copies or sent > last + 1:  # a gap: a backup was put back here, and what came after it is gone
            copies = os.urandom(4).hex()
        ack.update(after=last, copies=copies, now=now)
        if sent == last and content and content == digest:
            return {**ack, "after": after}
        if sent <= last:
            return {"error": "Conflict", "after": last}
        db.meta_set_json(conn, "sent:" + device, [sent, digest, last])
        db.meta_set(conn, "copies:" + device, copies)
    elif last:  # from a collector before the numbers, now or long ago: never over what is known, and asked for again
        events = [row for row in events if not conn.execute("SELECT 1 FROM events WHERE id=?", (row[0],)).fetchone()]
        conn.execute("DELETE FROM meta WHERE k=?", ("copies:" + device,))
    if "limits" in body:
        plans = body["limits"]
        if not isinstance(plans, list) or len(plans) > 40:
            raise ValueError
        known = [x for x in (limits.received(plan, now) for plan in plans) if x]
        if db.meta_json(conn, "limits:" + device) != known:
            db.meta_set_json(conn, "limits:" + device, known)
    if events:
        store_events(conn, ((row, calls_in(row)) for row in events), device)
    if sent is None:  # from before the numbers, so maybe 2.4.2: its names of these may be typed words
        sessions = [[source, sid, "" if source in db.UNTRUSTED["title"] else title,
                     "" if source in db.UNTRUSTED["project"] else project] for source, sid, title, project in sessions]
    conn.executemany(
        "INSERT INTO sessions(source, id, title, project, dirty) VALUES (?,?,?,?,0) "
        # A copy of the conversation on another machine may know less: an empty field never wipes a known one.
        "ON CONFLICT(source,id) DO UPDATE SET title=CASE WHEN excluded.title<>'' THEN excluded.title ELSE title END, "
        "project=CASE WHEN excluded.project<>'' THEN excluded.project ELSE project END", sessions,
    )
    conn.executemany(  # a name the machine has taken back
        "UPDATE sessions SET title=CASE title WHEN ' ' THEN '' ELSE title END, "
        "project=CASE project WHEN ' ' THEN '' ELSE project END WHERE source=? AND id=?",
        [(source, sid) for source, sid, *names in sessions if db.NO_NAME in names])
    mark_seen(conn, device, now)
    return ack


def daily_event(source, row, now):
    if not isinstance(row, dict) or row.keys() != DAILY_FIELDS:
        return None
    if not all(integer(row[k]) for k in DAILY_FIELDS - {"day", "provider", "model", "kind"}):
        return None
    if not text_field(row["day"], 10, 10) or not text_field(row["kind"], 1, 200):
        return None
    if not row["calls"] and any(row[k] for k in DAILY_FIELDS - {"day", "provider", "model", "kind"}):
        return None  # all zero takes the day back
    if not text_field(row["provider"], 1, 40) or not text_field(row["model"], 1, 120):
        return None
    try:
        day = dt.date.fromisoformat(row["day"])
    except ValueError:
        return None
    if day.isoformat() != row["day"]:
        return None
    fixed = config.parse_fixed_offset(HOME_ZONE)
    home = fixed[1] if fixed else None if HOME_ZONE.lower() in ("", "system", "local") else ZoneInfo(HOME_ZONE)
    if day > dt.datetime.fromtimestamp(now / 1000, home).date():
        return None
    noon = dt.datetime.combine(day, dt.time(12), home)
    # Noon stands for the whole day. Before noon that would be in the future, where no chart looks.
    when = min(int(noon.timestamp() * 1000), now)
    key = ":".join((source, row["day"], row["provider"], row["model"], row["kind"]))
    event = [key, source, row["kind"], DAILY_SOURCES[source], row["provider"], row["model"],
             row["model"], row["model"], "day", when, row["input_tokens"],
             row["cache_read_tokens"], row["cache_write_tokens"], 0, row["output_tokens"],
             row["cost_micros"] / 1_000_000, None, None]
    return (event, row["calls"]) if valid_event(event, now) else None


def daily_rows(file, source, now, made):
    """made: {day: when the newest file that spoke of it was made}. An older one says nothing of that day any more. One that
    does not say when counts as the oldest. made[""]: when this began to be written down. Of a day of which nothing is
    written, a file from before that may be older than what is stored: it only adds or raises."""
    raw = file.read(4 * MB + 1)
    if len(raw) > 4 * MB:
        raise ValueError
    body = json.loads(raw.decode())
    if (not isinstance(body, dict) or not integer(body.get("schema"), 1, 1) or body.get("tz") != HOME_ZONE
            or not isinstance(body.get("source"), str) or not isinstance(body.get("generated_at"), str)
            or not isinstance(body.get("rows"), list)):
        raise ValueError
    known, stamp, unsure = dict(made), min(iso_ms(body["generated_at"]), now), set()
    with closing(db.open_db()) as conn:
        for row in body["rows"]:
            found = daily_event(source, row, now)
            if found:
                day = row["day"]
                if stamp < known.get(day, 0):
                    continue
                if day not in known and stamp < known.get("", 0):
                    stored = conn.execute("SELECT %s, calls FROM events WHERE id=?" % db.EVENT_COLUMNS, (found[0][0],)).fetchone()
                    if stored and not (stored["calls"] and size(found[0]) >= size(stored)):
                        unsure.add(day)
                        made.pop(day, None)
                        continue
                if day not in unsure:
                    made[day] = stamp
            yield found


def month_rows(file, now):
    with gzip.GzipFile(fileobj=file, mode="rb") as stream:
        # Check the full gzip (including its trailer) before committing any chunks.
        remaining = MONTH_UNPACKED
        while block := stream.read(min(MB, remaining + 1)):
            remaining -= len(block)
            if remaining < 0 or file.tell() > MONTH_LIMIT:
                raise ValueError
        stream.rewind()
        remaining = MONTH_UNPACKED
        skipping = False
        while True:
            line = stream.readline(min(LINE_LIMIT, remaining) + 1)
            if not line:
                return
            remaining -= len(line)
            if remaining < 0 or file.tell() > MONTH_LIMIT:
                raise ValueError
            if skipping or len(line) > LINE_LIMIT:
                if not skipping:
                    yield None
                skipping = not line.endswith(b"\n")
                continue
            try:
                row = json.loads(line.decode())
            except (ValueError, RecursionError):
                row = None
            yield (row, calls_in(row)) if valid_event(row, now) else None


def is_search(query):
    """Whether it asks for the lists searched or in another order."""
    return bool({"q", "sort"} & parse_qs(query).keys())


def hung_up(asker):
    """Whether who asked has closed the line."""
    return bool(select.select([asker], [], [], 0)[0]) and not asker.recv(1, socket.MSG_PEEK)


class HubServer(socketserver.ThreadingUnixStreamServer):
    server_name = "localhost"
    server_port = 0
    timeout = 0.2
    request_queue_size = 128  # Tailscale opens a connection for every file of a page, and gives up when the queue is full

    def __init__(self, path, owner):
        self.socket_path = path
        self.owner = owner
        # As a browser writes it in the Origin header.
        self.origin = (os.environ.get("TALLY_ORIGIN") or config.HUB["origin"]).rstrip("/").lower()
        if not self.origin or self.origin == "null":
            raise ValueError
        self.import_dir = os.environ.get("TALLY_COLLECT_DIR") or os.environ.get("TALLY_IMPORT_DIR", "/var/lib/tally-collect/out")
        self.export_dir = os.environ.get("TALLY_EXPORT_DIR", "/var/lib/tally-export")
        self.holiday = os.environ.get("TALLY_HOLIDAY")  # a folder of the owner's own, see `dressed`
        self.stop = threading.Event()
        self.write_lock = threading.Lock()
        self.compute_lock = threading.Lock()
        self.quick_lock = threading.Lock()
        self.cache_lock = threading.Lock()
        self.revision = self.seen_revision = 0
        self.settings = 0  # changed by somebody at the page: what was added up before is gone at once
        self.cache = OrderedDict()
        self.bound = None
        super().__init__(path, HubHandler)

    def server_bind(self):
        path = self.socket_path
        try:
            existing = os.lstat(path)
        except FileNotFoundError:
            existing = None
        if existing and stat.S_ISSOCK(existing.st_mode):
            with socket.socket(socket.AF_UNIX) as probe:
                probe.settimeout(1)
                if probe.connect_ex(path) == errno.ECONNREFUSED:
                    os.unlink(path)
        super().server_bind()
        self.bound = os.lstat(path)
        os.chmod(path, 0o660)

    def server_close(self):
        super().server_close()
        try:
            if self.bound and os.path.samestat(self.bound, os.lstat(self.socket_path)):
                os.unlink(self.socket_path)
        except FileNotFoundError:
            pass

    def handle_error(self, request, client_address):
        log_failure(sys.exc_info()[1])

    @contextmanager
    def write(self):
        with self.write_lock, closing(db.open_db()) as conn:
            changed = set()
            conn.create_function("shown", 1, changed.add)
            for number, (what, event, when) in enumerate(WATCHED):
                conn.execute("CREATE TEMP TRIGGER shown%d AFTER %s %s BEGIN SELECT shown('%s'); END" % (number, event, when, what))
            with conn:
                yield conn
            self.revision += "data" in changed
            self.seen_revision += "seen" in changed

    def save_setting(self, key, value):
        with self.write() as conn:
            db.meta_set_json(conn, key, value)
        self.settings += 1

    def cache_key(self, path, query):
        files = (config.PRICES_PATH, config.USER_PRICES_PATH, config.SUBSCRIPTIONS_PATH, config.USER_SUBSCRIPTIONS_PATH)
        return (path, query, config.zone_id(), tuple(map(config._file_sig, files)), self.settings)

    def stamp(self, path):
        """How far what an answer to this shows has been written."""
        return self.revision, path == "/api/overview" and self.seen_revision

    def kept(self, key):
        with self.cache_lock:
            cached = self.cache.get(key)
            if cached:
                until, packed, stamp, made = cached
                now = time.monotonic()
                if now < until and (stamp == self.stamp(key[0]) or now - made < HOLD):
                    self.cache.move_to_end(key)
                    return packed

    def answer(self, path, query, asker=None):
        # What is ready goes out at once, also while something else is being added up.
        ready = self.kept(self.cache_key(path, query))
        if ready:
            return ready
        args = parse_qs(query)
        # One long sum at a time: there are two processors and little memory. The overview of a short time, which every open
        # page asks for again and again, takes its turn apart and does not wait behind one.
        quick = path == "/api/overview" and args.get("lists") == ["0"] and args.get("range", [""])[0] in ("today", "24h", "7d")
        searches = path == "/api/overview" and is_search(query)
        with self.quick_lock if quick else self.compute_lock:
            key = self.cache_key(path, query)
            ready = self.kept(key)  # somebody may have asked for the same
            if ready:
                return ready
            if searches and asker and hung_up(asker):  # typing on, the page has asked another one and taken this one back
                raise BrokenPipeError
            # "Today" and the hours of a chart move on. A zone's midnight is at a full quarter of an hour.
            now = time.time()
            until = min(now + 300, now // 900 * 900 + 900)
            stamp, made = self.stamp(path), time.monotonic()  # before the read: what comes meanwhile is not in it
            with closing(db.open_db()) as conn:
                conn.execute("BEGIN")
                if path in ("/api/overview", "/api/glance"):
                    payload = (analytics.build_overview(conn, args, hourly=True) if path == "/api/overview"
                               else analytics.build_glance(conn, hourly=True))
                    payload["limits"] = known_limits(conn)
                    if path == "/api/overview":
                        payload["refresh"] = config.refresh_payload()  # a page that stays open hears of another choice
                elif path == "/api/calls":
                    payload = analytics.build_calls(conn, args, hourly=True)
                elif path == "/api/names":
                    payload = analytics.build_names(conn, args, hourly=True)
                elif path == "/api/tools":
                    payload = known_tools(conn)
                else:
                    payload = analytics.build_session(conn, args)
            packed = gzip.compress(compact(payload), compresslevel=3)
            if path != "/api/session" and len(packed) <= 32 * MB:
                # The page computes relative time itself. Expire when a device changes state.
                for row in payload.get("by_device", ()):
                    limit = config.DEVICE_BY_ID.get(row["id"], {}).get("stale_hours")
                    if limit and row["state"] == "ok":
                        until = min(until, row["last_sync"] / 1000 + limit * 3600)
                for plan in payload.get("limits", ()):
                    until = min([until] + [w["resets"] / 1000 for w in plan["windows"] if w["resets"]])
                with self.cache_lock:
                    self.cache[key] = (time.monotonic() + until - time.time(), packed, stamp, made)
                    self.cache.move_to_end(key)
                    if searches:  # each letter typed is another question: only the last two are kept
                        for old in [k for k in self.cache if k[0] == path and is_search(k[1])][:-2]:
                            del self.cache[old]
                    while len(self.cache) > 24 or sum(len(v[1]) for v in self.cache.values()) > 32 * MB:
                        self.cache.popitem(last=False)
            return packed

    def import_file(self, directory, name, source=None):
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as file:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                return
            if name == "heartbeat":
                with self.write() as conn:
                    mark_seen(conn, OWN, info.st_mtime_ns // 10**6)
                return
            if info.st_size > (4 * MB if source else MONTH_LIMIT):
                return
            key = "import:" + name
            signature = [info.st_mtime_ns, info.st_size]
            with closing(db.open_db()) as conn:
                if (db.meta_json(conn, key) or {}).get("signature") == signature:
                    return
                made = db.meta_json(conn, "made:" + source) or {} if source else {}
            now = time.time_ns() // 10**6
            rows = daily_rows(file, source, now, made) if source else month_rows(file, now)
            pending, bad = [], 0
            try:
                for item in rows:
                    if self.stop.is_set():
                        return
                    if item is None:
                        bad += 1
                        continue
                    pending.append(item)
                    if len(pending) == CHUNK_SIZE:
                        with self.write() as conn:
                            store_events(conn, pending, OWN)
                        pending.clear()
            except (gzip.BadGzipFile, zlib.error, EOFError, ValueError, RecursionError):
                pending.clear()
                bad += 1
            with self.write() as conn:
                if pending:
                    store_events(conn, pending, OWN)
                db.meta_set_json(conn, key, {"signature": signature, "bad": bad})
                if source:
                    db.meta_set_json(conn, "made:" + source, made)

    def import_files(self):
        for path, daily in ((self.import_dir, False), (self.export_dir, True)):
            try:
                directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            except OSError:
                continue
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        if self.stop.is_set():
                            return
                        name, source = entry.name, None
                        if daily:
                            source = name.removesuffix(".json")
                            if source not in DAILY_SOURCES or name != source + ".json":
                                continue
                        elif name != "heartbeat" and not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])\.jsonl\.gz", name):
                            continue
                        try:
                            self.import_file(directory, name, source)
                        except OSError:
                            continue
            finally:
                os.close(directory)

    def poll_imports(self):
        while not self.stop.is_set():
            try:
                self.import_files()
            except Exception as exc:
                log_failure(exc)
            self.stop.wait(60)


def accepts_gzip(header):
    quality = {}
    for item in header.lower().split(","):
        name, _, param = item.partition(";")
        try:
            quality[name.strip()] = float(param.strip().removeprefix("q=")) if param else 1.0
        except ValueError:
            continue
    return quality.get("gzip", quality.get("*", 0)) > 0


def dressed(page, folder):
    """The page with what `head.html` in the owner's folder says in its head: how it is dressed on a holiday. The files that this
    asks for are there under /holiday/. Without the folder, or that file in it, the page is what it always is."""
    try:
        return page.replace(b"  <title>", Path(folder, "head.html").read_bytes() + b"  <title>", 1)
    except OSError:
        return page


def unique_object(items):
    obj = dict(items)
    if len(items) != len(obj):
        raise ValueError
    return obj


class HubHandler(BaseHTTPRequestHandler):
    server_version = "Tally/" + config.VERSION
    sys_version = ""
    timeout = 10

    @property
    def hub(self):
        return cast(HubServer, self.server)

    def address_string(self):
        return "local"

    def log_message(self, format, *args):
        pass

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; "
                         "style-src 'self' 'unsafe-inline'; object-src 'none'; "
                         "base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        super().end_headers()

    def send_body(self, body, status=200, mime="application/json; charset=utf-8", packed=False):
        # Whoever asks again for what has not changed gets no second copy. It may keep one, but must ask each time.
        tag = tag_of(body) if status == 200 and self.command in ("GET", "HEAD") else None
        if tag and self.headers.get("If-None-Match") == tag:
            status, body = 304, b""
        encode = accepts_gzip(self.headers.get("Accept-Encoding", "") if hasattr(self, "headers") else "")
        encode = status != 304 and encode and (packed or len(body) > 2048) and not mime.startswith(("image/png", "image/x-icon"))
        if encode and not packed:
            body = gzip.compress(body, compresslevel=3)
        elif packed and body and not encode:
            body = gzip.decompress(body)
        self.send_response(status)
        self.send_header("Cache-Control", "private, no-cache" if tag else "no-store")
        self.send_header("Vary", "Accept-Encoding")
        if tag:
            self.send_header("ETag", tag)
        if status != 304:
            self.send_header("Content-Type", mime)
            if encode:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, payload, status=200):
        self.send_body(compact(payload), status)

    def send_error(self, code, message=None, explain=None):
        error = "internal error" if code == 500 else self.responses[code][0]
        self.send_json({"error": error}, code)

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError):
            return
        except (ValueError, RecursionError, OverflowError):
            self.send_error(400)
        except LookupError:
            self.send_error(404)
        except Exception as exc:
            log_failure(exc)
            self.send_error(500)

    def parse_request(self):
        if not super().parse_request():
            return False
        if self.request_version == "HTTP/0.9":  # comes without headers, so without a login
            self.close_connection = True
            return False
        if self.command == "GET" and self.path == "/healthz":
            return True
        if self.headers.get_all("Tailscale-User-Login") != [self.hub.owner]:
            self.send_error(403)
            return False
        return True

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path in ("/healthz", "/api/health"):
            self.send_json({"ok": True, "version": config.VERSION})
        elif url.path == "/api/config":
            self.send_json(config.config_payload())
        elif url.path in ("/api/overview", "/api/glance", "/api/calls", "/api/names", "/api/session", "/api/tools"):
            self.send_body(self.hub.answer(url.path, url.query, self.connection), packed=True)
        else:
            holiday = self.hub.holiday
            own = holiday and url.path.startswith("/holiday/")
            file = resolve_static(url.path.removeprefix("/holiday"), Path(holiday)) if own else resolve_static(url.path)
            if not file:
                return self.send_error(404)
            body = file.read_bytes()
            if holiday and not own and file.name == "index.html":
                body = dressed(body, holiday)
            self.send_body(body, mime=MIME[file.suffix.lower()])

    def do_POST(self):
        path = urlsplit(self.path).path
        push = path == "/api/push"
        if not push and path not in ("/api/config", "/api/prices"):
            return self.send_error(404)
        headers = self.headers
        if push:
            if ("Origin" in headers or "Sec-Fetch-Site" in headers or headers.get_all("X-Tally-Push") != ["1"]):
                return self.send_error(403)
        elif (headers.get_all("Origin") != [self.hub.origin]
              or headers.get_all("Sec-Fetch-Site") not in (None, ["same-origin"])):
            return self.send_error(403)
        if len(headers.get_all("Content-Type", [])) != 1 or headers.get_content_type() != "application/json":
            return self.send_error(415)
        if headers.get_all("Content-Encoding") != (["gzip"] if push else None):
            return self.send_error(415)
        lengths = headers.get_all("Content-Length")
        if not lengths:
            return self.send_error(411)
        sent = headers.get("X-Tally-Sent") if push else None  # not from a collector before the numbers
        if sent is not None and not re.fullmatch("[0-9]{1,16}", sent):
            return self.send_error(400)
        if "Transfer-Encoding" in headers or len(lengths) != 1 or not re.fullmatch("[0-9]+", lengths[0]):
            return self.send_error(400)
        size = int(lengths[0])
        if size > (PUSH_LIMIT if push else MB):
            return self.send_error(413)
        raw = self.rfile.read(size)
        if len(raw) != size:
            return self.send_error(400)
        if push:
            with self.hub.write() as conn:
                try:
                    with gzip.GzipFile(fileobj=io.BytesIO(raw), mode="rb") as stream:
                        unpacked = stream.read(UNPACKED_LIMIT + 1)
                except (gzip.BadGzipFile, EOFError, zlib.error):
                    raise ValueError from None
                if len(unpacked) > UNPACKED_LIMIT:
                    return self.send_error(413)
                try:
                    payload = store_push(conn, json.loads(unpacked.decode(), object_pairs_hook=unique_object),
                                         int(sent) if sent else None, hashlib.blake2b(raw, digest_size=8).hexdigest())
                except ValueError:
                    conn.rollback()
                    # With the time here: a call may only be refused because its machine's clock is ahead.
                    return self.send_json({"error": "Bad Request", "now": time.time_ns() // 10**6}, 400)
            if "ok" not in payload:
                return self.send_json(payload, 409)
            if config.CONFIG["refresh"]:  # how often to send. Nothing said: as often as ever
                payload = dict(payload, refresh=config.CONFIG["refresh"])
        else:
            body = json.loads(raw.decode(), object_pairs_hook=unique_object)
            if not isinstance(body, dict):
                return self.send_error(400)
            with self.hub.compute_lock, self.hub.quick_lock:  # no sum is under way while what it goes by changes
                if path == "/api/config":
                    payload = config.save_config(body, self.hub.save_setting)
                else:
                    payload = config.save_model_price(body, self.hub.save_setting)
        self.send_json(payload)


def make_server():
    owner = os.environ.get("TALLY_OWNER_LOGIN", "")
    if not owner.strip():
        raise ValueError("TALLY_OWNER_LOGIN required")
    path = os.environ["TALLY_SOCKET"]
    config.set_data_dir(os.environ["TALLY_DATA_DIR"])
    init_storage()
    return HubServer(path, owner)


def main():
    with make_server() as server:
        signal.signal(signal.SIGTERM, lambda *_: server.stop.set())
        worker = threading.Thread(target=server.poll_imports)
        worker.start()
        try:
            while not server.stop.is_set():
                server.handle_request()
        finally:
            server.stop.set()
            worker.join()
