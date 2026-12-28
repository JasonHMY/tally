"""Headless runs that leave no log, known from the ledger of the script that started them."""

import hashlib
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from tally import db
from tally.ingest import INGESTORS, ledger

WHEN = "2026-11-24T21:31:46"  # no offset: the local time of the machine that wrote it


def line(ts=WHEN, model="opus", tokens=(10, 200, 30, 40), cost=1.25, **more):
    names = ("input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens")
    return json.dumps({"ts": ts, "model": model, "label": "PRIVATE words", "pool": "PRIVATE", "cost_usd": cost,
                       **dict(zip(names, tokens)), "error": "PRIVATE", **more})


CLAUDE = line()
CODEX = line(provider="codex", model="gpt-6.2-sol", tokens=(1000, 600, 100, 50), cost=0.01, estimated=False)
BILLED = line(tokens=(0, 0, 0, 0), cost=8.66, billing="api", ok=False)  # billed, no tokens listed, not a guess


def stored(text, source, model, numbers, billed=None):
    """The row of that line as the first ones were stored. Another id would count them again."""
    session = "dispatch-" + hashlib.sha256(text.encode()).hexdigest()[:16]
    event_id = "codex:%s:run:%s" % (session, model) if source == "codex" else "claude:run:%s:%s" % (session, model)
    agent, provider = {"codex": ("Codex", "openai"), "claude": ("Claude Code", "anthropic")}[source]
    ms = int(datetime.fromisoformat(json.loads(text)["ts"]).timestamp() * 1000)
    return db.make_event(event_id, source, session, agent, provider, model, "session", ms, *numbers,
                         reported_cost=billed)


OLD = (
    stored(CLAUDE, "claude", "claude-opus-5-5", (10, 200, 30, 40), 1.25),
    stored(CODEX, "codex", "gpt-6.2-sol", (300, 600, 100, 50)),  # Codex's input has the cache inside
    stored(BILLED, "claude", "claude-opus-5-5", (0, 0, 0, 0), 8.66),
)


class Ledger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "ledger"
        self.root.mkdir()
        db.init_db(Path(self.tmp.name) / "tally.db")
        self.conn = db.open_db(Path(self.tmp.name) / "tally.db")
        db.keep_rows(self.conn)  # as a real run does

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def write(self, *lines, name="dispatch-2026-11-Laptop.jsonl", end="\n"):
        with open(self.root / name, "a", encoding="utf-8", newline="") as file:
            file.write("\n".join(lines) + end)

    def read(self):
        ledger.ingest(self.conn, roots=[self.root])
        self.conn.commit()

    def rows(self, columns=db.EVENT_COLUMNS):
        return [tuple(r) for r in self.conn.execute("SELECT %s FROM events ORDER BY id" % columns)]

    def test_a_line_that_is_stored_already_changes_nothing(self):
        db.insert_events(self.conn, list(OLD))
        self.conn.execute("UPDATE events SET dirty=0")  # sent long ago
        self.conn.commit()
        before = self.rows("*")
        self.write(CLAUDE, CODEX, BILLED)
        self.read()
        self.assertEqual(self.rows("*"), before)
        written = self.conn.total_changes
        self.read()
        self.assertEqual((self.rows("*"), self.conn.total_changes), (before, written))

    def test_an_empty_database_gets_the_same_rows(self):
        self.write(CLAUDE, CODEX, BILLED)
        self.read()
        self.assertEqual(self.rows(), sorted(OLD))

    def test_a_new_line_is_counted_once(self):
        self.write(CLAUDE)
        self.read()
        self.conn.execute("UPDATE events SET dirty=0")
        new = line(ts="2026-12-29T10:00:00", model="claude-sonnet-5-6", tokens=(1, 2, 3, 4), cost=0.5)
        self.write(new)
        self.read()
        self.read()
        self.assertEqual(sorted(self.rows("model, input, cache_read, cache_write, output, reported_cost, dirty")),
                         [("claude-opus-5-5", 10, 200, 30, 40, 1.25, 0), ("claude-sonnet-5-6", 1, 2, 3, 4, 0.5, 1)])

    def test_what_is_nothing(self):
        none = (None, None, None, None)
        self.write(
            line(tokens=none, cost=0.0, error="400"),  # refused
            line(tokens=(0, 0, 0, 0), cost=None),
            line(tokens=none, cost=None, seconds=0.0),  # a test of the script
            line(tokens=none, cost=8.0, estimated=True),  # the budget, not a bill
            line(provider="codex", tokens=none, cost=3.0),  # Codex's figure is from a price list, never a bill
            line(provider="antigravity"),  # that tool has logs of its own
            line(provider="somebody"),
        )
        self.read()
        self.assertEqual(self.rows(), [])

    def test_a_guessed_cost_is_not_taken(self):
        self.write(line(estimated=True))
        self.read()
        self.assertEqual(self.rows("output, reported_cost"), [(40, None)])

    def test_a_short_name_is_55_only_in_its_month(self):
        self.write(line(ts="2026-11-30T23:00:00", model="sonnet"), line(ts="2026-12-23T09:00:00", model="opus"),
                   line(ts="2026-12-23T09:00:01", model="claude-haiku-5-5[1m]", provider="anthropic"),
                   line(ts="2026-12-23T09:00:02", model="/Users/somebody/model", provider="claude"))
        self.read()
        self.assertEqual(sorted(r[0] for r in self.rows("model")),
                         ["claude-haiku-5-5", "claude-sonnet-5-5", "opus", "unknown"])

    def test_a_time_with_an_offset(self):
        self.write(line(ts="2026-12-23T09:00:00+08:00"), line(ts="2026-12-23T01:00:00Z", provider="claude"))
        self.read()
        self.assertEqual({r[0] for r in self.rows("time")}, {1797987600000})

    def test_bad_lines_and_a_half_written_one(self):
        self.write("not json", "[1]", "", "[" * 100_000, line(ts=12), line(ts="yesterday"), line(tokens=("12", 0, 0, 1)),
                   line(tokens=(1.5, 0, 0, 1)), line(tokens=(10**13, 0, 0, 1)), line(ts=None))
        with open(self.root / "dispatch-2026-11-Laptop.jsonl", "ab") as file:
            file.write(b"\xff\xfe broken\n")
        last = line(model={"a": 1}, provider=["codex"])
        good = line(model={"a": 1})
        self.write(last, good[:40], end="")
        self.read()
        self.assertEqual(self.rows(), [])
        with open(self.root / "dispatch-2026-11-Laptop.jsonl", "r+b") as file:  # the rest of the last line arrives
            file.seek(-40, 2)
            file.truncate()
            file.write(good.encode() + b"\n")
        self.read()
        self.assertEqual(self.rows("model, output"), [("unknown", 40)])

    def test_nothing_private_is_stored(self):
        self.write(CLAUDE, CODEX)
        self.read()
        self.assertEqual(len(self.rows()), 2)
        self.assertNotIn("PRIVATE", "\n".join(self.conn.iterdump()))

    def test_a_copy_from_another_machine_is_the_same_runs(self):
        self.write(CLAUDE, CODEX)
        self.write(CLAUDE, CODEX, name="dispatch-2026-11-Desktop.jsonl")
        self.write(line(cost=2.0), name="other-2026-11.jsonl")  # not the ledger of runs
        self.read()
        self.assertEqual(len(self.rows()), 2)

    def test_no_folder(self):
        ledger.ingest(self.conn, roots=[self.root / "gone"])
        self.assertEqual(self.rows(), [])

    def test_it_runs_with_the_other_readers(self):
        self.assertIn(("ledger", ledger.ingest), INGESTORS)


if __name__ == "__main__":
    unittest.main()
