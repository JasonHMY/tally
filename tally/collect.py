"""Read local usage, deliver pending rows once, and exit. Or, for a machine that may not send, do one half of that on
each of two machines (tally/relay.py)."""

import argparse
import fcntl
import gzip
import http.client
import json
import os
import sys
import time
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

from . import config, db, due, ingest, relay
from .ingest import plans
from .relay import TransferError

BATCH = 5000
PACKED = 4 * 1024**2
UNPACKED = 32 * 1024**2
AGAIN_SECONDS = 180
BEAT = 600  # with nothing new, a frequent sender says at least this often that it is there
DAY_MS = 86_400_000  # the hub takes calls up to a day ahead
TIME = 1 + db.EVENT_COLUMNS.split(", ").index("time")  # after the rowid
SESSION_COLUMNS = db.SENT_SESSION
DUE = {"events": "dirty=1", "sessions": "dirty IN (1,4,5,6)"}  # see db.TAKEN_BACK
HEADERS = {"Content-Type": "application/json", "Content-Encoding": "gzip", "X-Tally-Push": "1"}
# What the hub says is wrong with every request of this machine, as it goes into the log.
AT_FAULT = {"device": "hub-does-not-list-this-machine", "version": "hub-wants-another-version"}


@dataclass
class Stats:
    events: int = 0
    sessions: int = 0
    sent: int = 0
    rejected: int = 0
    refused: int = 0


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
        # How often the hub wants to be sent to. An answer without it is one of a hub where nobody picked, or an older one.
        try:
            every = config.checked_refresh(ack.get("refresh"))
        except ValueError:
            every = None
        db.meta_set_json(conn, "refresh", every)
        db.meta_set(conn, "heard", time.time())
        if isinstance(copies, str) and type(after) is int:
            if copies != (db.meta_json(conn, "again") or [None])[0] or after < int(db.meta_get(conn, "sent", 0)):
                sent = conn.execute("SELECT 1 FROM events WHERE dirty=0 LIMIT 1").fetchone()  # nothing yet on a new machine
                db.meta_set_json(conn, "again", [copies, 0 if sent else None])
                conn.execute("UPDATE events SET dirty=1 WHERE dirty=2")  # refused by an older hub, maybe for its time alone
                conn.execute("UPDATE sessions SET dirty=1 WHERE dirty=0")
                conn.execute("DELETE FROM meta WHERE k='limits_said'")  # it may have lost them too
        db.meta_set(conn, "sent", number)
        db.meta_set(conn, "sent_here", number)  # an older version counts in `sent` alone: see db._after_an_older_version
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
            if exc.code == 409 and said.get("reason") in AT_FAULT:  # no record is at fault: all stay due
                raise TransferError(AT_FAULT[said["reason"]])
            elif exc.code == 409 and type(said.get("after")) is int and said["after"] >= number:
                if db.meta_get(conn, "cursor"):
                    # What is fetched and kept here (see relay) knows less than the hub has taken: it was put back, or an
                    # answer was lost, which looks the same. Send all of it once more: see _heard.
                    with conn:
                        conn.execute("DELETE FROM meta WHERE k='again'")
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


def _every(conn):
    """Seconds between two rounds, as the hub said last."""
    return db.meta_json(conn, "refresh") or due.EVERY


def _beaten(conn):
    """Whether the hub has been heard recently enough that the next round will do to say that this machine is there."""
    try:
        age = time.time() - float(db.meta_get(conn, "heard"))
    except (TypeError, ValueError):
        return False
    return 0 <= age and age + _every(conn) <= BEAT + due.STEP


def _other_limits(told, plans_):
    """Whether these say something the hub has not been told (`told`, from its last answer). When a number was read is shown too, and what is an hour
    old no longer: a later reading counts once it is ten minutes later."""
    def parts(found):
        """What is said, without when it was read, and when."""
        read = [plan.get("at") or 0 for plan in found]
        read += [window.get("at") or 0 for plan in found for window in plan.get("windows", ())]
        said = [{**plan, "at": 0, "windows": [{**window, "at": 0} for window in plan.get("windows", ())]} for plan in found]
        return sorted(json.dumps(plan, sort_keys=True) for plan in said), max(read, default=0)

    (said, read), (before, then) = parts(plans_), parts(told)
    return said != before or read - then >= BEAT * 1000


def push(conn, url, device, stats, limits=True, paced=False):
    """paced: this is one of many rounds (the job). What the hub has heard already is not sent again each time, so that
    it can keep its answers."""
    opener = build_opener(ProxyHandler({}), NoRedirect())
    with conn:
        if not db.meta_get(conn, "set_aside_again"):
            # Once: an older collector set everything aside when the hub did not list the machine.
            conn.execute("UPDATE events SET dirty=1 WHERE dirty=2")
            conn.execute("UPDATE sessions SET dirty=1 WHERE dirty=2")
            db.meta_set(conn, "set_aside_again", 1)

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
            stats.refused = status  # it has not arrived
            return
        if status not in (200, None):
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
            # An older hub says of a machine it does not take what it says of a bad record. An empty request tells.
            if status:
                if _post(conn, opener, url, _pack(device, [], []), 0, 0, stats)[0] != 200:
                    raise TransferError("hub-refuses-even-an-empty-request")
                # Its list may have been put right between the two: once more, and only a second refusal counts.
                status = _post(conn, opener, url, data, len(events), len(sessions), stats)[0]
                if status not in (200, 400, 413, 422):
                    raise TransferError("HTTP-%d" % status)
            if status != 200:  # only what stays refused is said: a split may get through, and a list be put right
                stats.rejected += 1
                stats.refused = status or stats.refused
        if status == 200:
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
        if not events and not sessions and (last_event or last_session or paced and _beaten(conn)):
            break
        send(events, sessions)
        if events:
            last_event = events[-1][0]
        if sessions:
            last_session = sessions[-1][0]
        if len(events) < BATCH and len(sessions) < BATCH:
            break
    # By itself and last: a hub from before this key refuses it, and everything else has arrived by then.
    # Not for another machine's calls: what is read here is this one's plans.
    found, unread = plans.look(conn) if limits else ([], True)
    found = found[:40]
    # `told`: what the hub answered for. None where that is not known: an answer was lost, an older version sent in
    # between, or the hub keeps this machine's calls under another name.
    sent, told = db.meta_get(conn, "limits_sent"), db.meta_json(conn, "limits_said")
    if found:
        news = not paced or told is None or _other_limits(told, found)
    else:
        # None any more is worth saying as well, and only if every file could be read. Also when it may not have been
        # heard. A machine that never told of any says nothing of it.
        news = not unread and (sent == "1" or sent is not None and told is None)
    if news:
        with conn:
            conn.execute("DELETE FROM meta WHERE k='limits_said'")
        status, _ = _post(conn, opener, url, _pack(device, [], [], limits=found), 0, 0, stats)
        if status != 200:
            raise TransferError("limits-HTTP-%d" % status)
        with conn:
            db.meta_set(conn, "limits_sent", int(bool(found)))
            db.meta_set_json(conn, "limits_said", found)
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


def _trim_logs(data):
    for name in ("collect.log", "collect.err.log"):
        path = data / "logs" / name
        if path.is_file() and not path.is_symlink() and path.stat().st_size > 1024**2:
            path.write_bytes(b"")


@contextmanager
def _alone(data):
    """False while another run has the data folder."""
    data.mkdir(parents=True, exist_ok=True)
    with (data / "collect.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True


def _ingest():
    """The tools that could not be read."""
    with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink):
        return ingest.ensure_fresh(force=True, db_path=config.DB_PATH)


def _apart(job):
    """Run `job` in a process and session of its own: a connection that goes away ends this one, not what was begun.
    The lock on the data folder is held until both have ended."""
    pid = os.fork()
    if pid == 0:
        code = 1
        try:
            os.setsid()
            null = os.open(os.devnull, os.O_RDWR)  # nothing of it may keep the connection open
            for stream in (0, 1, 2):
                os.dup2(null, stream)
            job()
            code = 0
        finally:
            os._exit(code)
    if os.waitpid(pid, 0)[1]:
        raise RuntimeError


def _count_and_note():
    failed = _ingest()
    with closing(db.open_db()) as conn, conn:
        db.meta_set_json(conn, "unread", failed)


def hand_over(cursor, out):
    """--hand-over: read the logs as ever, and write what is new to `out` for the machine that sends it."""
    if not os.environ.get("TALLY_DATA_DIR"):
        config.set_data_dir(config.HOME / ".local/share/tally")  # not inside the release that runs
    start = time.monotonic()
    try:
        with _alone(config.DATA) as free:
            if not free:
                return relay.BUSY
            db.init_db()
            with closing(db.open_db()) as conn, conn:
                relay.track(conn)
            _apart(_count_and_note)  # no connection to the database is open: the other process makes its own
            with closing(db.open_db()) as conn:
                failed = db.meta_json(conn, "unread")
                events, sessions = relay.hand_over(conn, cursor, failed, out)
        out.flush()
    except Exception as exc:
        print("hand-over failed=%s" % type(exc).__name__, file=sys.stderr)
        return 1
    print("events=%d sessions=%d seconds=%.2f %s" % (
        events, sessions, time.monotonic() - start, "failed=" + ",".join(failed) if failed else "ok"), file=sys.stderr)
    return 0


def _note(data, path, every=None, took=None):
    """Note when the next round is due (tally/due.py): after a round that took so long, or while it is still under way.
    Should it be cut off then, the next one waits at least as long as ever: what killed it may do so again."""
    if every is None:
        try:
            with closing(db.open_db(path)) as conn:
                every = _every(conn)
        except Exception:
            every = due.EVERY
    now = time.time()
    due.note(data, now, now + (max(every, due.EVERY) if took is None else due.after(every, took)))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--push")
    target.add_argument("--out", type=Path)
    target.add_argument("--hand-over", nargs="?", const="", metavar="CURSOR",
                        help="for the machine that fetches: write what is new to standard output")
    parser.add_argument("--device", choices=config.SENDERS)
    parser.add_argument("--from", dest="source", metavar="HOST",
                        help="send what that machine counted, fetched over ssh, not what is here")
    parser.add_argument("--ssh-config", metavar="FILE", help="with --from: the file ssh takes its settings from")
    parser.add_argument("--no-ingest", action="store_true", help="with --from: send what was fetched before")
    parser.add_argument("--when-due", action="store_true",
                        help="for a job that starts every minute: run when the hub's interval is up, else end")
    args = parser.parse_args(argv)
    if (args.push is None) != (args.device is None):
        parser.error("--push and --device must be used together")
    if args.source is not None and (args.push is None or not relay.HOST.fullmatch(args.source)):
        parser.error("--from takes user@host or host, and goes with --push")
    if args.ssh_config and not args.source:
        parser.error("--ssh-config goes with --from")
    if args.when_due and args.hand_over is not None:
        parser.error("--when-due does not go with --hand-over")
    if args.hand_over is not None:
        return hand_over(args.hand_over, sys.stdout.buffer)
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
    waiting = ""
    mine = False
    # What is fetched is kept apart from what this machine reads itself: none of the one is ever sent as the other.
    data = config.DATA / "relay" / args.device if args.source else config.DATA
    path = data / "tally.db" if args.source else config.DB_PATH
    try:
        with _alone(data) as free:
            if not free:
                return 0
            mine = True
            _trim_logs(data)
            db.init_db(path)
            _note(data, path)
            if args.out:
                with closing(db.open_db(path)) as conn, conn:
                    watch_months(conn)
            if not args.no_ingest:
                if args.source:
                    stage = "fetch"
                    with closing(db.open_db(path)) as conn:
                        failures.extend(relay.take_over(conn, args.source, data, args.ssh_config))
                else:
                    stage = "ingest"
                    failures.extend(_ingest())
            stage = "push" if args.push else "out"
            with closing(db.open_db(path)) as conn:
                if args.push:
                    push(conn, args.push.rstrip("/") + "/api/push", args.device, stats, limits=not args.source,
                         paced=args.when_due)
                    if stats.refused or stats.rejected:
                        failures.append("push-HTTP-%d" % stats.refused if stats.refused else "push-invalid")
                else:
                    export(conn, args.out, stats)
                    if not failures:
                        with _atomic(args.out / "heartbeat"):
                            pass
                    if stats.rejected:  # said, but the machine is alive: after the heartbeat
                        failures.append("out-invalid")
    except relay.NotNow as exc:  # nothing is sent, so the hub does not take the other machine for alive
        waiting = str(exc)
    except TransferError as exc:
        failures.append("%s-%s" % (stage, exc))
    except Exception as exc:
        failures.append("%s-%s" % (stage, type(exc).__name__))
    took = time.monotonic() - start
    if mine:
        _note(data, path, took=took)
    print("events=%d sessions=%d bytes=%d rejected=%d seconds=%.2f %s" % (
        stats.events, stats.sessions, stats.sent, stats.rejected, took,
        "failed=" + ",".join(failures) if failures else "waiting=" + waiting if waiting else "ok"), flush=True)
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
