"""When the collector's next round is (`--when-due`, docs/hub.md). The job starts every minute. A start that is not due
ends here, before the large parts of the program are loaded; one that is nearly due waits for the second.

Every round notes when the next one is (collect.py), also one that is run by hand."""

import argparse
import fcntl
import json
import os
import time

from . import config

NAME = "next-run"  # in the data folder of the job
EVERY = 600  # seconds between rounds, where the hub says nothing
REST = 3  # after a round at least so many times its own length of nothing: it must not slow the machine down
WAIT = 65  # a round that is due within this is waited for. The job starts every 60
STAY = 3600  # then the process ends, and the next start is a fresh one
LONGEST = 4 * 3600  # a file that asks for more is not believed
STEP = 5  # how often the clock is looked at while waiting: the machine may have slept, or the clock was set


def folder(device=None, source=None):
    """The data folder of the job: the one that sends for another machine has its own."""
    return config.DATA / "relay" / device if source and device else config.DATA


def after(every, took):
    """How long after the end of a round that took so long the next one begins."""
    return min(max(every - took, REST * took), LONGEST)


def note(data, at, then):
    """Written at `at`: the next round is at `then`, both by the clock."""
    tmp = data / (NAME + ".%d.tmp" % os.getpid())
    try:
        tmp.write_text(json.dumps({"at": at, "next": then}), encoding="ascii")
        os.replace(tmp, data / NAME)
    except OSError:
        tmp.unlink(missing_ok=True)


def left(data):
    """Seconds until the next round, 0 when it is due. Also 0 when what is noted is no use, or the clock was set back:
    better one round too many than one that never comes."""
    try:
        said = json.loads((data / NAME).read_bytes())
        at, then = float(said["at"]), float(said["next"])
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
        return 0
    now = time.time()
    if not (at - STEP <= now and at < then <= at + LONGEST):
        return 0
    return max(0, then - now)


def main(argv):
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--device")
    parser.add_argument("--from", dest="source")
    args, _ = parser.parse_known_args(argv)
    data = folder(args.device, args.source)
    if left(data) > WAIT:
        return 0
    data.mkdir(parents=True, exist_ok=True)
    with (data / (NAME + ".lock")).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0  # another process waits already
        from . import collect  # only now: it loads all the readers
        began, code = time.monotonic(), 0
        while True:
            wait = left(data)
            if wait > WAIT:
                return code
            if wait:
                time.sleep(min(wait, STEP))
                continue
            code = collect.main(argv)
            # Still due: another run has the data folder, or nothing could be noted.
            if not left(data) or time.monotonic() - began >= STAY:
                return code
