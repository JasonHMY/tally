"""Tally receiver. Only the trusted local proxy may connect to the socket."""

import datetime as dt
import errno
import gzip
import hashlib
import io
import json
import os
import re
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
from typing import cast
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from . import analytics, config, db, limits
from .analytics import HOUR_MS
from .http_server import MIME, compact, resolve_static, tag_of
from .ingest import DAILY_SOURCES

HOME_ZONE, OWN = config.HUB["timezone"], config.HUB["own"]
MB = 1024 * 1024
PUSH_LIMIT = 4 * MB
UNPACKED_LIMIT = 32 * MB
MONTH_LIMIT = 64 * MB
MONTH_UNPACKED = 1024 * MB
LINE_LIMIT = 4096
CHUNK_SIZE = 2000
EVENT_STRINGS = ((1, 300), (1, 40), (0, 200), (1, 60), (1, 40), (1, 120), (0, 200), (0, 200), (1, 20))
DAILY_FIELDS = {"day", "provider", "model", "kind", "calls", "input_tokens", "output_tokens",
                "cache_read_tokens", "cache_write_tokens", "cost_micros"}

UPSERT = db.upsert_sql(("device", "calls"), dirty=0)
HOURLY_SQL = analytics.group_sql(
    ("time / %d * %d AS time" % (HOUR_MS, HOUR_MS), "device", "source", "session", "agent", "provider",
     "model", "raw_model", "fingerprint", "kind", analytics.BRACKET_SQL + " AS bracket"),
    "time >= ? AND time < ?", detail=True,
)
# The writes that change what an answer shows. A heartbeat only moves "last seen", which the overview alone shows.
WATCHED = (
    ("data", "INSERT ON events", ""), ("data", "UPDATE ON events", ""), ("data", "INSERT ON sessions", ""),
    ("data", "UPDATE ON sessions", "WHEN old.title<>new.title OR old.project<>new.project"),
    ("data", "INSERT ON meta", "WHEN new.k NOT GLOB 'import:*'"),
    ("seen", "INSERT ON devices", ""), ("seen", "UPDATE ON devices", ""),
)


def log_failure(exc):
    tb = exc.__traceback__
    while tb.tb_next:
        tb = tb.tb_next
    print("%s %s:%d" % (type(exc).__name__, tb.tb_frame.f_code.co_name, tb.tb_lineno), file=sys.stderr)


def refresh_hours(conn, hours):
    for start in hours:
        conn.execute("DELETE FROM hourly WHERE time=?", (start,))
        conn.execute("INSERT INTO hourly " + HOURLY_SQL, (start, start + HOUR_MS))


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
        config.use_hub_prices(prices)
        conn.execute("CREATE TABLE IF NOT EXISTS hourly AS " + HOURLY_SQL, (0, 0))
        conn.execute("CREATE INDEX IF NOT EXISTS idx_hourly_time ON hourly(time)")
        if db.meta_get(conn, "hourly_sql") != HOURLY_SQL:
            hours = conn.execute("SELECT DISTINCT time / ? * ? FROM events", (HOUR_MS, HOUR_MS))
            refresh_hours(conn, (row[0] for row in hours))
            db.meta_set(conn, "hourly_sql", HOURLY_SQL)


def store_events(conn, rows, device):
    # Only actual inserts and changes fire these triggers. Moving a call affects both hours.
    touched = set()
    conn.create_function("touch_hour", 1, lambda ms: touched.add(ms // HOUR_MS * HOUR_MS))
    conn.execute("CREATE TEMP TRIGGER added AFTER INSERT ON events BEGIN SELECT touch_hour(new.time); END")
    conn.execute("CREATE TEMP TRIGGER changed AFTER UPDATE ON events BEGIN "
                 "SELECT touch_hour(old.time), touch_hour(new.time); END")
    # A whole account is nobody's machine. But what the server's own files say, others may have written: it stays the server's.
    conn.executemany(UPSERT, (
        (*row, "account" if row[1] in config.ACCOUNT_SOURCES and device != OWN else device, calls)
        for row, calls in rows
    ))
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


def store_push(conn, body):
    if not isinstance(body, dict) or body.keys() - {"limits"} != {"v", "device", "events", "sessions"}:
        raise ValueError
    device, events, sessions = body["device"], body["events"], body["sessions"]
    if not integer(body["v"], 1, 1) or device not in config.SENDERS:
        raise ValueError
    if not all(isinstance(items, list) and len(items) <= 5000 for items in (events, sessions)):
        raise ValueError
    now = time.time_ns() // 10**6
    if not all(valid_event(row, now) for row in events) or not all(map(valid_session, sessions)):
        raise ValueError
    if "limits" in body:
        plans = body["limits"]
        if not isinstance(plans, list) or len(plans) > 40:
            raise ValueError
        known = [x for x in (limits.received(plan, now) for plan in plans) if x]
        if db.meta_json(conn, "limits:" + device) != known:
            db.meta_set_json(conn, "limits:" + device, known)
    if events:
        store_events(conn, ((row, calls_in(row)) for row in events), device)
    conn.executemany(
        "INSERT INTO sessions(source, id, title, project, dirty) VALUES (?,?,?,?,0) "
        # A copy of the conversation on another machine may know less: an empty field never wipes a known one.
        "ON CONFLICT(source,id) DO UPDATE SET title=CASE WHEN excluded.title<>'' THEN excluded.title ELSE title END, "
        "project=CASE WHEN excluded.project<>'' THEN excluded.project ELSE project END", sessions,
    )
    mark_seen(conn, device, now)
    return {"ok": True, "events": len(events), "sessions": len(sessions)}


def daily_event(source, row, now):
    if not isinstance(row, dict) or row.keys() != DAILY_FIELDS:
        return None
    if not all(integer(row[k]) for k in DAILY_FIELDS - {"day", "provider", "model", "kind"}):
        return None
    if not row["calls"] or not text_field(row["day"], 10, 10) or not text_field(row["kind"], 1, 200):
        return None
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
    noon = dt.datetime.combine(day, dt.time(12), home)
    # Noon stands for the whole day. Before noon that would be in the future, where no chart looks.
    when = min(int(noon.timestamp() * 1000), now)
    key = ":".join((source, row["day"], row["provider"], row["model"], row["kind"]))
    event = [key, source, row["kind"], DAILY_SOURCES[source], row["provider"], row["model"],
             row["model"], row["model"], "day", when, row["input_tokens"],
             row["cache_read_tokens"], row["cache_write_tokens"], 0, row["output_tokens"],
             row["cost_micros"] / 1_000_000, None, None]
    return (event, row["calls"]) if valid_event(event, now) else None


def daily_rows(file, source, now):
    raw = file.read(4 * MB + 1)
    if len(raw) > 4 * MB:
        raise ValueError
    body = json.loads(raw.decode())
    if (not isinstance(body, dict) or not integer(body.get("schema"), 1, 1) or body.get("tz") != HOME_ZONE
            or not isinstance(body.get("source"), str) or not isinstance(body.get("generated_at"), str)
            or not isinstance(body.get("rows"), list)):
        raise ValueError
    for row in body["rows"]:
        yield daily_event(source, row, now)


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
        self.stop = threading.Event()
        self.write_lock = threading.Lock()
        self.compute_lock = threading.Lock()
        self.cache_lock = threading.Lock()
        self.revision = self.seen_revision = 0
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

    def cache_key(self, path, query):
        files = (config.PRICES_PATH, config.USER_PRICES_PATH, config.SUBSCRIPTIONS_PATH, config.USER_SUBSCRIPTIONS_PATH)
        return (path, query, config.zone_id(), tuple(map(config._file_sig, files)), self.revision,
                path == "/api/overview" and self.seen_revision)

    def kept(self, key):
        with self.cache_lock:
            cached = self.cache.get(key)
            if cached and time.monotonic() < cached[0]:
                self.cache.move_to_end(key)
                return cached[1]

    def answer(self, path, query):
        # What is ready goes out at once, also while something else is being added up.
        ready = self.kept(self.cache_key(path, query))
        if ready:
            return ready
        with self.compute_lock:
            key = self.cache_key(path, query)
            ready = self.kept(key)  # somebody may have asked for the same
            if ready:
                return ready
            args = parse_qs(query)
            # "Today" and the hours of a chart move on. A zone's midnight is at a full quarter of an hour.
            now = time.time()
            until = min(now + 300, now // 900 * 900 + 900)
            with closing(db.open_db()) as conn:
                conn.execute("BEGIN")
                if path in ("/api/overview", "/api/glance"):
                    payload = (analytics.build_overview(conn, args, hourly=True) if path == "/api/overview"
                               else analytics.build_glance(conn, hourly=True))
                    payload["limits"] = known_limits(conn)
                elif path == "/api/calls":
                    payload = analytics.build_calls(conn, args, hourly=True)
                elif path == "/api/names":
                    payload = analytics.build_names(conn, args, hourly=True)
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
                    self.cache[key] = (time.monotonic() + until - time.time(), packed)
                    self.cache.move_to_end(key)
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
            now = time.time_ns() // 10**6
            rows = daily_rows(file, source, now) if source else month_rows(file, now)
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
        elif url.path in ("/api/overview", "/api/glance", "/api/calls", "/api/names", "/api/session"):
            self.send_body(self.hub.answer(url.path, url.query), packed=True)
        else:
            file = resolve_static(url.path)
            if not file:
                return self.send_error(404)
            self.send_body(file.read_bytes(), mime=MIME[file.suffix.lower()])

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
                payload = store_push(conn, json.loads(unpacked.decode(), object_pairs_hook=unique_object))
        else:
            body = json.loads(raw.decode(), object_pairs_hook=unique_object)
            if not isinstance(body, dict):
                return self.send_error(400)
            with self.hub.compute_lock:
                if path == "/api/config":
                    payload = config.save_timezone(body.get("timezone"), self.hub.save_setting)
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
