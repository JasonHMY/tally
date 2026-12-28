"""Read local usage, deliver pending rows once, and exit."""

import argparse
import fcntl
import gzip
import http.client
import json
import os
import time
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

from . import config, db, ingest
from .ingest import plans

BATCH = 5000
PACKED = 4 * 1024**2
UNPACKED = 32 * 1024**2
AGAIN_SECONDS = 180
DAY_MS = 86_400_000  # the hub takes calls up to a day ahead
TIME = 1 + db.EVENT_COLUMNS.split(", ").index("time")  # after the rowid
SESSION_COLUMNS = db.SENT_SESSION
DUE = {"events": "dirty=1", "sessions": "dirty IN (1,4,5)"}  # see db.TAKEN_BACK
HEADERS = {"Content-Type": "application/json", "Content-Encoding": "gzip", "X-Tally-Push": "1"}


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
    return "" if db.holds_secret(text) else text[:80]


def _pack(device, events, sessions, **more):
    raw = _json({
        "v": 1, "device": device,
        "events": [row[1:] for row in events],
        "sessions": [[source, sid, _title(title), project] for _, source, sid, title, project in sessions],
        **more,
    })
    if len(raw) <= UNPACKED:
        data = gzip.compress(raw, compresslevel=1, mtime=0)
        if len(data) <= PACKED:
            return data
    return None


def _said(exc):
    """What the hub says with a refusal."""
    try:
        said = json.loads(exc.read(4097))
    except (OSError, http.client.HTTPException, ValueError):
        said = None
    exc.close()
    return said if isinstance(said, dict) else {}


def _heard(conn, number, ack):
    """After a request that was taken. The hub names the copies it keeps of every machine's calls. When that name is a new
    one, or the hub has forgotten requests it took (a backup was put back), it is sent everything once more."""
    copies, after = ack.get("copies"), ack.get("after")
    with conn:
        if isinstance(copies, str) and type(after) is int:
            if copies != (db.meta_json(conn, "again") or [None])[0] or after < int(db.meta_get(conn, "sent", 0)):
                sent = conn.execute("SELECT 1 FROM events WHERE dirty=0 LIMIT 1").fetchone()  # nothing yet on a new machine
                db.meta_set_json(conn, "again", [copies, 0 if sent else None])
                conn.execute("UPDATE events SET dirty=1 WHERE dirty=2")  # refused by an older hub, maybe for its time alone
                conn.execute("UPDATE sessions SET dirty=1 WHERE dirty=0")
        db.meta_set(conn, "sent", number)
        early = db.meta_get(conn, "early")
        if early and type(ack.get("now")) is int and int(early) <= ack["now"] + DAY_MS:
            conn.execute("UPDATE events SET dirty=1 WHERE dirty=3")
            db.meta_set(conn, "early", "")


def _post(conn, opener, url, data, events, sessions, stats):
    """The status, and what the hub says if it refuses. Each request has the number after the last that was taken, so
    that one which arrives late does not undo what came after it. A retry keeps its number."""
    number = int(db.meta_get(conn, "sent", 0)) + 1
    for attempt in range(3):
        if attempt:
            time.sleep(attempt)
        stats.sent += len(data)
        request = Request(url, data=data, headers={**HEADERS, "X-Tally-Sent": str(number)})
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
                _heard(conn, number, ack)
                return 200, ack
        except HTTPError as exc:
            said = _said(exc)
            if exc.code == 409 and type(said.get("after")) is int and said["after"] >= number:
                number = said["after"] + 1  # this machine was put back, or an answer was lost. What is sent is of now
            elif 400 <= exc.code < 500:
                return exc.code, said
            elif not 500 <= exc.code < 600 or attempt == 2:
                raise TransferError("HTTP-%d" % exc.code)
        except (OSError, http.client.HTTPException):
            if attempt == 2:
                raise TransferError("network")
        except ValueError:
            raise TransferError("bad-ack")
    return 409, {}


def _pending(conn, table, columns, after):
    sql = "SELECT rowid, %s FROM %s WHERE %s AND rowid>? ORDER BY rowid LIMIT ?" % (columns, table, DUE[table])
    return [tuple(r) for r in conn.execute(sql, (after, BATCH))]


def _mark(conn, table, columns, rows, dirty):
    if rows:
        args = ",".join("?" * (len(rows[0]) - 1))
        sql = "UPDATE %s SET dirty=%d WHERE %s AND rowid=? AND (%s) IS (%s)" % (table, dirty, DUE[table], columns, args)
        conn.executemany(sql, rows)


def push(conn, url, device, stats):
    opener = build_opener(ProxyHandler({}), NoRedirect())

    def send(events, sessions):
        try:
            data = _pack(device, events, sessions)
        except (TypeError, ValueError):
            data = None
        status, said = _post(conn, opener, url, data, len(events), len(sessions), stats) if data else (None, {})
        now = said.get("now")
        if len(events) == 1 and not sessions and status == 400 and type(now) is int and events[0][TIME] > now + DAY_MS:
            with conn:  # nothing is wrong but this machine's clock: see _heard
                conn.execute("UPDATE events SET dirty=3 WHERE rowid=?", (events[0][0],))
                db.meta_set(conn, "early", min(events[0][TIME], int(db.meta_get(conn, "early") or events[0][TIME])))
            return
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
    # By itself and last: a hub from before this key refuses it, and everything else has arrived by then.
    found, unread = plans.look(conn)
    # None any more is worth saying as well, once, and only if every file could be read.
    if found or (not unread and db.meta_get(conn, "limits_sent") == "1"):
        status, _ = _post(conn, opener, url, _pack(device, [], [], limits=found[:40]), 0, 0, stats)
        if status != 200:
            raise TransferError("limits-HTTP-%d" % status)
        with conn:
            db.meta_set(conn, "limits_sent", int(bool(found)))
    # Last what the hub has had already, when it asks for it: for a while in each run, from where the last one stopped.
    until = time.monotonic() + AGAIN_SECONDS
    while (again := db.meta_json(conn, "again")) and again[1] is not None and time.monotonic() < until:
        rows = [tuple(r) for r in conn.execute(
            "SELECT rowid, %s FROM events WHERE rowid>? AND dirty<2 ORDER BY rowid LIMIT ?" % db.EVENT_COLUMNS, (again[1], BATCH))]
        if rows:
            send(rows, [])
        if db.meta_json(conn, "again") == again:  # it may have asked anew
            with conn:
                db.meta_set_json(conn, "again", [again[0], rows[-1][0] if rows else None])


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
            count, long = 0, []
            with _atomic(out / (month + ".jsonl.gz")) as tmp:
                with gzip.GzipFile(filename="", mode="wb", fileobj=tmp, compresslevel=1, mtime=0) as stream:
                    for row in rows:
                        line = _json(tuple(row)) + b"\n"
                        if len(line) > 4096:  # the hub would not read it either: leave it out, send the rest
                            long.append((row["id"],))
                            continue
                        if stream.tell() + len(line) > 1024**3:
                            raise TransferError("file-limit")
                        stream.write(line)
                        count += 1
                size = tmp.tell()
                if size > 64 * 1024**2:
                    raise TransferError("file-limit")
            conn.executemany("UPDATE events SET dirty=2 WHERE id=?", long)
            conn.execute("UPDATE events SET dirty=0" + where + " AND dirty=1", bounds)
            conn.execute("DELETE FROM meta WHERE k=?", ("left_month:" + month,))
        stats.events += count
        stats.sent += size
        stats.rejected += len(long)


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
                with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink):
                    failures.extend(ingest.ensure_fresh(force=True, db_path=config.DB_PATH))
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
                    if stats.rejected:  # said, but the machine is alive: after the heartbeat
                        failures.append("out-invalid")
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
