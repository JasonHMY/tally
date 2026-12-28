"""Read local usage, deliver pending rows once, and exit."""

import argparse
import fcntl
import gzip
import http.client
import json
import os
import re
import time
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

from . import config, db, ingest
from .ingest import claude

BATCH = 5000
PACKED = 4 * 1024**2
UNPACKED = 32 * 1024**2
SESSION_COLUMNS = "source, id, title, project"
HEADERS = {"Content-Type": "application/json", "Content-Encoding": "gzip", "X-Tally-Push": "1"}
SECRET = re.compile(
    r"(?<![a-z0-9])sk-|ghp_|AKIA[A-Z0-9]{4,}|password\s*[:=]|-----BEGIN [A-Z0-9 ]*PRIVATE KEY", re.I | re.ASCII
)


@dataclass
class Stats:
    events: int = 0
    sessions: int = 0
    sent: int = 0
    rejected: int = 0
    refused: int = 0


class TransferError(Exception):
    """Only safe, fixed messages may reach the log."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _title(text):
    if SECRET.search(text) or any(len(set(token)) >= 8 for token in re.findall(r"[A-Za-z0-9+/_-]{32,}", text)):
        return ""
    return text[:80]


def _pack(device, events, sessions):
    raw = _json({
        "v": 1, "device": device,
        "events": [row[1:] for row in events],
        "sessions": [[source, sid, _title(title), project] for _, source, sid, title, project in sessions],
    })
    if len(raw) <= UNPACKED:
        data = gzip.compress(raw, compresslevel=1, mtime=0)
        if len(data) <= PACKED:
            return data
    return None


def _post(opener, url, data, events, sessions, stats):
    request = Request(url, data=data, headers=HEADERS)
    for attempt in range(3):
        if attempt:
            time.sleep(attempt)
        stats.sent += len(data)
        try:
            with opener.open(request, timeout=30) as response:
                if response.status != 200:
                    raise TransferError("HTTP-%d" % response.status)
                body = response.read(4097)
                if len(body) > 4096:
                    raise TransferError("bad-ack")
                if response.length:
                    raise http.client.IncompleteRead(body, response.length)
                ack = json.loads(body)
                if (not isinstance(ack, dict) or ack.get("ok") is not True
                        or type(ack.get("events")) is not int or ack["events"] != events
                        or type(ack.get("sessions")) is not int or ack["sessions"] != sessions):
                    raise TransferError("bad-ack")
                return 200
        except HTTPError as exc:
            exc.close()
            if 400 <= exc.code < 500:
                return exc.code
            if not 500 <= exc.code < 600 or attempt == 2:
                raise TransferError("HTTP-%d" % exc.code)
        except (OSError, http.client.HTTPException):
            if attempt == 2:
                raise TransferError("network")
        except ValueError:
            raise TransferError("bad-ack")


def _pending(conn, table, columns, after):
    sql = "SELECT rowid, %s FROM %s WHERE dirty=1 AND rowid>? ORDER BY rowid LIMIT ?" % (columns, table)
    return [tuple(r) for r in conn.execute(sql, (after, BATCH))]


def _mark(conn, table, columns, rows, dirty):
    if rows:
        args = ",".join("?" * (len(rows[0]) - 1))
        sql = "UPDATE %s SET dirty=%d WHERE dirty=1 AND rowid=? AND (%s) IS (%s)" % (table, dirty, columns, args)
        conn.executemany(sql, rows)


def push(conn, url, device, stats):
    opener = build_opener(ProxyHandler({}), NoRedirect())

    def send(events, sessions):
        try:
            data = _pack(device, events, sessions)
        except (TypeError, ValueError):
            data = None
        status = _post(opener, url, data, len(events), len(sessions), stats) if data else None
        if status not in (200, None):
            stats.refused = status
            if status not in (400, 413, 422) or not (events or sessions):
                raise TransferError("HTTP-%d" % status)
        if status != 200:
            # Split the combined list, including batches with just one row of each kind.
            mid = (len(events) + len(sessions)) // 2
            if mid:
                cut = max(0, mid - len(events))
                send(events[:mid], sessions[:cut])
                send(events[mid:], sessions[cut:])
                return
            stats.rejected += 1
        else:
            stats.events += len(events)
            stats.sessions += len(sessions)
        dirty = 0 if status == 200 else 2
        with conn:
            _mark(conn, "events", db.EVENT_COLUMNS, events, dirty)
            _mark(conn, "sessions", SESSION_COLUMNS, sessions, dirty)

    last_event = last_session = 0
    while True:
        events = _pending(conn, "events", db.EVENT_COLUMNS, last_event)
        sessions = _pending(conn, "sessions", SESSION_COLUMNS, last_session)
        if not events and not sessions and (last_event or last_session):
            break
        send(events, sessions)
        if events:
            last_event = events[-1][0]
        if sessions:
            last_session = sessions[-1][0]
        if len(events) < BATCH and len(sessions) < BATCH:
            break


@contextmanager
def _atomic(path):
    # A regular exclusive create inherits the service umask, including group read.
    tmp = path.with_name(".%s.%s.tmp" % (path.name, uuid4().hex))
    file = tmp.open("xb")
    try:
        with file:
            yield file
            file.flush()
            os.fsync(file.fileno())
        os.replace(tmp, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        tmp.unlink(missing_ok=True)


def watch_months(conn):
    """Remember the month a row was moved out of: its file has to be written again too."""
    conn.execute("DROP TRIGGER IF EXISTS left_month")
    conn.execute(
        "CREATE TRIGGER left_month AFTER UPDATE OF time ON events "
        "WHEN strftime('%Y-%m', OLD.time/1000, 'unixepoch') <> strftime('%Y-%m', NEW.time/1000, 'unixepoch') "
        "BEGIN INSERT INTO meta(k, v) VALUES ('left_month:' || strftime('%Y-%m', OLD.time/1000, 'unixepoch'), '') "
        "ON CONFLICT(k) DO NOTHING; END")


def export(conn, out, stats):
    out.mkdir(parents=True, exist_ok=True)
    months = conn.execute(
        "SELECT strftime('%Y-%m', time/1000, 'unixepoch') FROM events WHERE dirty=1 "
        "UNION SELECT substr(k, 12) FROM meta WHERE k LIKE 'left_month:%' ORDER BY 1").fetchall()
    for (month,) in months:
        if not month:
            raise TransferError("invalid-month")
        bounds = conn.execute("SELECT strftime('%s', ?1)*1000, strftime('%s', ?1, '+1 month')*1000",
                              (month + "-01",)).fetchone()
        # Keep writers out until the rows in the renamed file are marked clean.
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            where = " WHERE time>=? AND time<?"
            rows = conn.execute("SELECT " + db.EVENT_COLUMNS + " FROM events" + where + " ORDER BY time", bounds)
            count = 0
            with _atomic(out / (month + ".jsonl.gz")) as tmp:
                with gzip.GzipFile(filename="", mode="wb", fileobj=tmp, compresslevel=1, mtime=0) as stream:
                    for row in rows:
                        line = _json(tuple(row)) + b"\n"
                        if len(line) > 4096 or stream.tell() + len(line) > 1024**3:
                            raise TransferError("file-limit")
                        stream.write(line)
                        count += 1
                size = tmp.tell()
                if size > 64 * 1024**2:
                    raise TransferError("file-limit")
            conn.execute("UPDATE events SET dirty=0" + where + " AND dirty=1", bounds)
            conn.execute("DELETE FROM meta WHERE k=?", ("left_month:" + month,))
        stats.events += count
        stats.sent += size


def ask_old_calls(conn):
    """Once: the Claude calls read before the reader kept the model asked for and the effort get them.

    Reads the logs again into a scratch database and copies nothing but that one text, and only onto calls that are
    known already, so what is counted cannot change. Cut off three times, it gives up.
    """
    tries = db.meta_get(conn, "asked_v1") or "0"
    if tries in ("done", "3"):
        return
    with conn:
        db.meta_set(conn, "asked_v1", int(tries) + 1)
    scratch = config.DATA / "again.tmp.db"
    parts = [Path(str(scratch) + tail) for tail in ("", "-wal", "-shm")]
    try:
        for part in parts:
            part.unlink(missing_ok=True)
        db.init_db(scratch)
        with closing(db.open_db(scratch)) as fresh:
            claude.ingest(fresh)
            fresh.commit()
        conn.execute("ATTACH ? AS fresh", (str(scratch),))
        with conn:
            conn.execute("UPDATE events SET raw_model=f.raw_model, dirty=1 FROM fresh.events f "
                         "WHERE f.id=events.id AND events.calls>0 AND f.raw_model<>events.raw_model")
            db.meta_set(conn, "asked_v1", "done")
        conn.execute("DETACH fresh")
    finally:
        for part in parts:
            part.unlink(missing_ok=True)


def _trim_logs():
    for name in ("collect.log", "collect.err.log"):
        path = config.DATA / "logs" / name
        if path.is_file() and not path.is_symlink() and path.stat().st_size > 1024**2:
            path.write_bytes(b"")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--push")
    target.add_argument("--out", type=Path)
    parser.add_argument("--device", choices=config.SENDERS)
    parser.add_argument("--no-ingest", action="store_true")
    args = parser.parse_args(argv)
    if (args.push is None) != (args.device is None):
        parser.error("--push and --device must be used together")
    if args.push is not None:
        try:
            url = urlsplit(args.push)
            port = url.port
        except ValueError:
            parser.error("invalid hub address")
        local = url.scheme == "http" and url.hostname in config.LOCAL_HOSTS
        if (not url.hostname or port == 0 or url.username is not None or url.path not in ("", "/")
                or url.query or url.fragment or (url.scheme != "https" and not local)):
            parser.error("--push requires an HTTPS origin")

    start = time.monotonic()
    stats = Stats()
    failures = []
    stage = "cache"
    try:
        config.DATA.mkdir(parents=True, exist_ok=True)
        with (config.DATA / "collect.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 0
            _trim_logs()
            db.init_db()
            if args.out:
                with closing(db.open_db()) as conn, conn:
                    watch_months(conn)
            if not args.no_ingest:
                stage = "ingest"
                with closing(db.open_db()) as conn, conn:
                    if not conn.execute("SELECT 1 FROM events LIMIT 1").fetchone():
                        db.meta_set(conn, "asked_v1", "done")
                with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink):
                    failures.extend(ingest.ensure_fresh(force=True, db_path=config.DB_PATH))
                    with closing(db.open_db()) as conn:
                        try:
                            ask_old_calls(conn)
                        except Exception as exc:  # the numbers themselves are read: send them
                            failures.append("asked-" + type(exc).__name__)
            stage = "push" if args.push else "out"
            with closing(db.open_db()) as conn:
                if args.push:
                    push(conn, args.push.rstrip("/") + "/api/push", args.device, stats)
                    if stats.refused or stats.rejected:
                        failures.append("push-HTTP-%d" % stats.refused if stats.refused else "push-invalid")
                else:
                    export(conn, args.out, stats)
                    if not failures:
                        with _atomic(args.out / "heartbeat"):
                            pass
    except TransferError as exc:
        failures.append("%s-%s" % (stage, exc))
    except Exception as exc:
        failures.append("%s-%s" % (stage, type(exc).__name__))
    print("events=%d sessions=%d bytes=%d rejected=%d seconds=%.2f %s" % (
        stats.events, stats.sessions, stats.sent, stats.rejected, time.monotonic() - start,
        "failed=" + ",".join(failures) if failures else "ok"))
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
