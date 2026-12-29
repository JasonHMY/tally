"""A record that several model calls went into is a total: it is not priced as one long prompt. Where the log cannot
show that there were several, it stays a `turn`.

The build of `BEFORE` reads the logs into a database, some of them are then deleted, and today's code goes on with that
database. Only `kind` (and with it `dirty`) may differ, only for the records that are known to be totals. Skipped where
the history does not reach back to `BEFORE` (a shallow clone, an archive).
"""

import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

from tally import analytics, config
from tests.test_cli_readers import opencode_db, write_json
from tests.test_same_as_before import lines

ROOT = Path(__file__).resolve().parent.parent
BEFORE = "c0aa29b"  # 2.9.2 as it begins
T = 1_796_000_000_000
# grok-4.7 has a higher price for a prompt of 200k and more: 4 and 12 dollars a million tokens instead of 2 and 6.
LONG, BASE = 1.212, 0.606  # 300,000 tokens in, 1,000 out

READ = r"""
import sys
from pathlib import Path
code, logs, database = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
sys.path.insert(0, code)
from tally import db
from tally.ingest import cline_family, copilot_vscode, mux, opencode
db.init_db(database)
conn = db.open_db(database)
db.keep_rows(conn)
for read in (lambda: opencode.ingest(conn, db_path=logs / "opencode.db"),
             lambda: opencode.ingest_kilo(conn, db_path=logs / "kilo.db"),
             lambda: opencode.ingest_micode(conn, db_path=logs / "mimocode.db"),
             lambda: mux.ingest(conn, [logs / "mux"]), lambda: copilot_vscode.ingest(conn, [logs / "vs"]),
             lambda: cline_family.ingest(conn, cline_dirs=[logs / "cline"])):
    result = read()
    assert not (result or {}).get("error"), result
    conn.commit()
"""


def numbers(inp, out):
    return {"input": inp, "output": out, "reasoning": 0, "cache": {"read": 0, "write": 0}}


def opencode_logs(path):
    def reply(at, tokens, cost=0):
        return {"role": "assistant", "modelID": "grok-4.7", "providerID": "xai", "cost": cost,
                "time": {"created": at, "completed": at + 500}, "tokens": numbers(*tokens)}

    def steps(mid, *each):
        return [("%s-%d" % (mid, n), mid, {"type": "step-finish", "tokens": numbers(*tokens)})
                for n, tokens in enumerate(each)]

    half = (150_000, 500)
    messages = [("several", T + 1, reply(T + 1, half)), ("paid", T + 2, reply(T + 2, half, cost=0.5)),
                ("one", T + 3, reply(T + 3, (300_000, 1000))),
                # the second step says nothing of a prompt: the numbers are one call's
                ("empty-step", T + 4, reply(T + 4, (300_000, 1000))),
                ("deleted", T + 5, reply(T + 5, half))]
    opencode_db(path, sessions=[("s", T)],
                messages=[(mid, "s", at, data) for mid, at, data in messages],
                v2=[("v2", "s", "assistant", T + 6, dict(reply(T + 6, (300_000, 1000)), model={"id": "grok-4.7"}))],
                parts=steps("several", half, half) + steps("paid", half, half) + steps("one", (300_000, 1000))
                + steps("empty-step", (300_000, 1000), (0, 0)) + steps("deleted", half, half))


def mux_logs(root):
    def answer(mid, at, context=300_000, **more):
        meta = dict({"model": "xai:grok-4.7", "timestamp": T + at,
                     "usage": {"inputTokens": 300_000, "outputTokens": 1000}}, **more)
        if context:
            meta["contextUsage"] = {"inputTokens": context, "outputTokens": 500}
        return {"id": mid, "role": "assistant", "metadata": meta}

    tool = {"model": "xai:grok-4.7", "usage": {"inputTokens": 300_000, "outputTokens": 1000}}
    lines(root / "sessions/w/chat.jsonl",
          answer("several", 10, 150_000), answer("one", 11), answer("no-last-step", 12, 0),
          # a step was begun and broke off: the numbers are the first step's
          answer("broke-off", 13, stepStartPartIndices=[0, 3], partial=True),
          # the summary of a compaction: `contextUsage` is how small the chat is afterwards
          answer("summary", 14, 20_000, compacted="user"),
          answer("asked-a-tool", 15, toolModelUsages=[tool]))
    # a call outside the chat has no id in the log: its own time and numbers make one
    lines(root / "sessions/w/headless-usage.jsonl", {"timestamp": T + 17, "model": "xai:grok-4.7",
                                                     "usage": {"inputTokens": 300_000, "outputTokens": 1000}})
    lines(root / "sessions/deleted/chat.jsonl", answer("deleted", 16, 150_000))


def vscode_logs(chats):
    def request(rid, at, prompt=150_000, last=500, models=("grok-4.7",)):
        data = {"requestId": rid, "timestamp": T + at, "modelId": "copilot/grok-4.7", "promptTokens": prompt,
                "completionTokens": 1000, "modelTotals": [
                    {"model": m, "inputTokens": 300_000, "cachedTokens": 0, "outputTokens": 1000} for m in models]}
        return data if last is None else dict(data, lastCallCompletionTokens=last)

    waiting = {k: v for k, v in request("patched", 26).items()
               if k not in ("promptTokens", "lastCallCompletionTokens", "modelTotals")}
    later = [{"kind": 1, "k": ["requests", 6, k], "v": request("patched", 26)[k]}
             for k in ("promptTokens", "lastCallCompletionTokens", "modelTotals")]
    lines(chats / "c.jsonl", {"kind": 0, "v": {"requests": [
        request("several", 20),
        # one call, or a host that gives the whole turn as the last call: not to be told apart
        request("one", 21, prompt=300_000, last=1000),
        request("two-models", 22, models=("grok-4.7", "grok-4.6")),
        request("no-last-call", 23, last=None),
        # compaction by hand: how large the chat is afterwards, and no output of a last call
        request("compacted", 24, prompt=20_000, last=0),
        # only the output of the last call is as large as the total: the input alone says too little
        request("same-output", 25, last=1000),
        waiting,
        # no id: the chat's name and the request's own time make one
        {k: v for k, v in request("", 28, prompt=300_000, last=1000).items() if k != "requestId"}]}}, *later)
    lines(chats / "deleted.jsonl", {"kind": 0, "v": {"requests": [request("deleted", 27)]}})


def cline_logs(root):
    def task(name, at, items, total=300_000, cost=0):
        said = [{"ts": T + at, "type": "say", "say": "subagent", "text": json.dumps(
            {"items": [{"inputTokens": i, "outputTokens": o} for i, o in items]})}] if items else []
        usage = {"source": "subagents", "tokensIn": total, "tokensOut": 1000, "cacheWrites": 0, "cacheReads": 0,
                 "cost": cost}
        write_json(root / "tasks" / name / "ui_messages.json",
                   said + [{"ts": T + at + 1, "type": "say", "say": "subagent_usage", "text": json.dumps(usage)}])
        write_json(root / "tasks" / name / "task_metadata.json",
                   {"model_usage": [{"model_id": "grok-4.7", "model_provider_id": "xai"}]})

    half = (150_000, 500)
    task("several", 30, [half, half])
    task("paid", 33, [half, half], cost=0.5)
    task("one", 36, [(300_000, 1000)])
    task("one-and-a-failed-one", 39, [(300_000, 1000), (0, 0)])
    task("nothing-said", 42, [])
    task("other-numbers", 45, [(100, 500), (100, 500)])
    task("deleted", 48, [half, half])


def rows(path):
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    found = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM events")}
    conn.close()
    return found


def money(row):
    price = analytics.price_of(row)
    return round(sum(config.cost_of(price, row["input"], row["cache_read"], row["cache_write"], row["cache_write_1h"],
                                    row["output"], row["reported_cost"])), 6)


OPENCODE = ("opencode", "kilo_cli", "micode")


def name_of(event_id):
    """`tool name-of-the-case`, from the id."""
    source, *rest = event_id.split(":")
    return "%s %s" % (source, rest[1] if source in OPENCODE else rest[0])


# The records that are totals now, with what they cost before and cost now.
TOTALS = dict({"%s %s" % (tool, case): pair for tool in OPENCODE
               for case, pair in (("several", (LONG, BASE)), ("paid", (0.5, 0.5)))},
              **{"mux several": (LONG, BASE), "copilot_vscode several": (LONG, BASE),
                 "copilot_vscode patched": (LONG, BASE), "cline several": (LONG, BASE), "cline paid": (0.5, 0.5)})


class Totals(unittest.TestCase):
    def test_what_an_older_version_read_is_marked_and_nothing_else_changes(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        try:
            kept = subprocess.run(["git", "-C", str(ROOT), "archive", BEFORE, "tally", "prices.json"],
                                  capture_output=True, check=True).stdout
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("the history does not reach %s here" % BEFORE)
        then = root / "then"
        with tarfile.open(fileobj=io.BytesIO(kept)) as archive:
            archive.extractall(then, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
        logs = root / "logs"
        for db_name in ("opencode", "kilo", "mimocode"):
            opencode_logs(logs / (db_name + ".db"))
        mux_logs(logs / "mux")
        chats = logs / "vs/workspaceStorage/h/chatSessions"
        vscode_logs(chats)
        cline_logs(logs / "cline")

        def read(code, database):
            home = root / "home"  # a home of its own: nothing of this machine's is found
            home.mkdir(exist_ok=True)
            env = dict(os.environ, HOME=str(home), USERPROFILE=str(home))
            done = subprocess.run([sys.executable, "-B", "-c", READ, str(code), str(logs), str(database)],
                                  capture_output=True, text=True, env=env)
            self.assertEqual(done.returncode, 0, done.stderr)
            return rows(database)

        old = read(then, root / "kept.db")
        self.assertEqual({r["kind"] for r in old.values()}, {"turn"})
        conn = sqlite3.connect(str(root / "kept.db"))
        conn.execute("UPDATE events SET dirty=0")  # all of it has been sent
        conn.commit()
        conn.close()
        # What the tools have thrown away since: it stays as it was counted.
        for db_name in ("opencode", "kilo", "mimocode"):
            conn = sqlite3.connect(str(logs / (db_name + ".db")))
            conn.execute("DELETE FROM message WHERE id='deleted'")
            conn.execute("DELETE FROM part WHERE message_id='deleted'")
            conn.commit()
            conn.close()
        shutil.rmtree(logs / "mux/sessions/deleted")
        (chats / "deleted.jsonl").unlink()
        shutil.rmtree(logs / "cline/tasks/deleted")
        # No id here comes from the time of a file or the place of a line: every file that is left gets another time, a
        # log of lines one line more, and every row is found again.
        for path in [f for f in logs.rglob("*") if f.is_file()]:
            if path.suffix == ".jsonl":
                with path.open("a", encoding="utf-8") as f:
                    f.write("{}\n")
            os.utime(path, (T / 1000 + 9999, T / 1000 + 9999))

        new = read(ROOT, root / "kept.db")
        self.assertEqual(new.keys(), old.keys())
        changed = {name_of(i): (money(old[i]), money(new[i])) for i in new if new[i]["kind"] != old[i]["kind"]}
        self.assertEqual(changed, TOTALS)
        for event_id, row in new.items():
            total = name_of(event_id) in TOTALS
            expected = dict(old[event_id], kind="session", dirty=1) if total else dict(old[event_id], dirty=0)
            self.assertEqual(row, expected, event_id)
            if not total:
                self.assertEqual(money(row), money(old[event_id]), event_id)
        deleted = [i for i in new if "deleted" in name_of(i)]
        self.assertEqual(len(deleted), 6)

        # An empty database comes to the same kinds.
        shutil.rmtree(root / "home")
        fresh = read(ROOT, root / "fresh.db")
        self.assertEqual({i: r["kind"] for i, r in fresh.items()}, {i: new[i]["kind"] for i in fresh})
        self.assertEqual(set(new) - set(fresh), set(deleted))
        # And a second look changes nothing.
        conn = sqlite3.connect(str(root / "kept.db"))
        conn.execute("UPDATE events SET dirty=0")
        conn.commit()
        conn.close()
        self.assertEqual({r["dirty"] for r in read(ROOT, root / "kept.db").values()}, {0})


if __name__ == "__main__":
    unittest.main()
