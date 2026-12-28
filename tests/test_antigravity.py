"""Invented Antigravity records, using the desktop 2.43.1 field numbers."""
from unittest.mock import patch

from tally.ingest import antigravity as ag
from tests.test_reader_history import Case


def var(n):
    return bytes([n]) if n < 128 else bytes([128 | n & 127]) + var(n >> 7)


def pb(*fields):
    return b"".join(var(i << 3) + var(v) if isinstance(v, int) else
                    var(i << 3 | 2) + var(len(v)) + v for i, v in fields)


def usage(key=b"r"):
    return pb((1, 1535), (2, 5), (3, 11), (4, 7), (5, 80), (9, 8), (10, 3), (11, key))


def gen(step, primary, *attempts):
    chat = pb((4, primary), (11, pb((1, 1))), (19, b"gemini-4-neon"),
              (9, pb((4, pb((1, 1796083200))))), *((17, pb((2, u))) for u in attempts))
    return pb((1, chat), (2, var(step) + var(step + 1)))


class Antigravity(Case):
    def store(self, steps=(), gens=(), root="a", cid="c"):
        return self.database(f"{root}/conversations/{cid}.db",
            "CREATE TABLE steps(idx INTEGER PRIMARY KEY,step_type,status,metadata)",
            "CREATE TABLE gen_metadata(idx INTEGER PRIMARY KEY,data)",
            *(("INSERT INTO steps VALUES(?,?,?,?)", s) for s in steps),
            *(("INSERT INTO gen_metadata VALUES(?,?)", (i, g)) for i, g in enumerate(gens)))

    def transcript(self, *rows, root="a", cid="c"):
        return self.jsonl(f"{root}/brain/{cid}/.system_generated/logs/transcript.jsonl", *rows)

    def scan(self):
        return ag.ingest(self.conn, roots=[("a", self.root / "a"), ("b", self.root / "b")])

    def rows(self):
        return {r["id"]: r for r in self.conn.execute("SELECT * FROM events WHERE calls>0")}

    def test_three_sources_and_retry_mirrors(self):
        self.transcript(dict(step_index=8, source="MODEL", input_tokens=5, output_tokens=11,
                             cache_read_tokens=80, model="gemini-4-neon-xhigh"))
        first, other = usage(), usage(b"second")
        step = pb((9, first), (28, pb((2, first))), (28, pb((2, other))), (23, 3))
        self.store([(8, 15, 3, step)], [gen(8, first, other, first)])
        self.scan()
        self.assertEqual(self.tokens(), 2 * 103)
        self.assertEqual(len(self.rows()), 2)
        row = self.rows()["antigravity:c:8"]
        self.assertEqual((row["cache_write"], row["output"], row["ttft_ms"]), (7, 11, 1000))
        self.assertEqual(self.scan()["events"], 0)

    def test_database_only_canceled_checkpoint_and_generation(self):
        self.store([(2, 15, 6, pb((9, usage()), (1, pb((1, 1796083201))))),
                    (3, 23, 3, pb((9, pb((5, 4))))), (4, 15, 7, pb((9, b"")))],
                   [gen(2, usage()), gen(9, pb((2, 2), (9, 5), (10, 6)))])
        self.scan()
        rows = self.rows()
        self.assertEqual(self.tokens(), 103 + 4 + 13)
        self.assertEqual(rows["antigravity:c:3"]["kind"], "compaction")
        self.assertEqual(rows["antigravity:c:9"]["time"], 1796083200000)
        row = rows["antigravity:c:2"]
        self.assertEqual((row["model"], row["time"], row["duration_ms"]), ("gemini-4-neon", 1796083201000, None))
        self.transcript(dict(step_index=2, source="MODEL", input_tokens=5, output_tokens=11, cache_read_tokens=80))
        self.scan()
        self.assertEqual(self.tokens(), 120)

    def test_no_id_mirror_only_once_and_independent_identical_steps(self):
        u = usage(b"")
        self.store(gens=[gen(1, u, u), gen(3, u, u, u)])
        self.scan()
        self.assertEqual(self.tokens(), 3 * 103)

    def test_fork_points_to_original_even_when_parent_missing_then_returns(self):
        turn = dict(step_index=3, source="MODEL", input_tokens=5, cache_read_tokens=80, output_tokens=11)
        self.transcript(turn)
        self.scan()
        self.store([(3, 15, 3, pb((9, usage()), (20, pb((4, b"parent"), (2, 2))))),
                    (5, 15, 3, pb((9, usage(b"new"))))])
        self.scan()
        self.assertEqual(set(self.rows()), {"antigravity:parent:2", "antigravity:c:5"})
        self.assertEqual(self.conn.execute("SELECT calls FROM events WHERE id='antigravity:c:3'").fetchone()[0], 0)
        self.store([(2, 15, 3, pb((9, usage())))], [gen(2, usage())], root="b", cid="parent")
        self.scan()
        self.assertEqual(self.tokens(), 206)
        self.assertEqual(self.rows()["antigravity:parent:2"]["ttft_ms"], 1000)

    def test_transcript_only_replayed_snapshot_write_and_invalid_tail(self):
        turn = dict(step_index=2, source="MODEL", cache_write_tokens=7)
        path = self.transcript(turn, turn, dict(step_index=4, source="SYSTEM", type="CHECKPOINT", cache_read_tokens=3))
        with path.open("a") as f:
            f.write('{"step_index":')
        self.scan()
        self.assertEqual(self.tokens(), 10)
        self.store(gens=[b"\x0a\xff", pb((1, pb((1, b"gemini-4-neon"))))])
        self.scan()
        self.assertEqual(self.tokens(), 10)
        self.assertEqual(self.rows()["antigravity:c:4"]["model"], "unknown")

    def test_database_only_discovery_and_same_conversation_in_two_homes(self):
        for root in (".gemini/antigravity-backup", ".t3/userdata/providers/antigravity/slot/antigravity-acp",
                     ".config/OpenBot/provider-accounts/account/antigravity-acp"):
            self.store(gens=[gen(2, usage())], root=root)
        with patch.object(ag, "HOME", self.root), patch.dict("os.environ", {}, clear=True):
            self.assertEqual(ag.ingest(self.conn)["roots"], 3)
        self.assertEqual(self.tokens(), 103)

    def test_cli_response_id_joins_unindexed_generation_and_repeated_step(self):
        turn = dict(step_index=7, source="MODEL", response_id="x", input_tokens=5, output_tokens=11,
                    cache_read_tokens=80)
        self.transcript(turn, dict(turn, step_index=9))
        self.store(gens=[pb((1, pb((4, usage(b"x")), (11, pb((1, 1))))))])
        self.scan()
        self.assertEqual(set(self.rows()), {"antigravity:c:7"})
        self.assertEqual(self.tokens(), 103)
        self.assertEqual(self.rows()["antigravity:c:7"]["ttft_ms"], 1000)

    def test_retry_with_different_id_without_timing_and_missing_fields(self):
        self.store([(8, 15, 7, pb((9, usage()), (28, pb((2, usage(b"retry")), (3, b"error")))))])
        self.transcript(dict(step_index=8, source="MODEL", output_tokens=11))
        self.scan()
        self.assertEqual(self.tokens(), 206)
        self.assertTrue(all(r["duration_ms"] is None for r in self.rows().values()))

    def test_same_request_in_copied_steps_retracts_old_duplicate(self):
        self.transcript(*(dict(step_index=i, source="MODEL", output_tokens=11) for i in (1, 2)))
        self.scan()
        self.store([(i, 15, 3, pb((9, usage()))) for i in (1, 2)])
        self.scan()
        self.assertEqual(self.tokens(), 103)
        self.assertEqual(self.conn.execute("SELECT sum(calls) FROM events").fetchone()[0], 1)

    def test_archived_database_and_direct_openbot_home(self):
        path = self.store(gens=[gen(2, usage())], root=".config/OpenBot/provider-accounts/account")
        archive = path.parent / "archived"
        archive.mkdir()
        path.rename(archive / path.name)
        with patch.object(ag, "HOME", self.root), patch.dict("os.environ", {}, clear=True):
            ag.ingest(self.conn)
        self.assertEqual(self.tokens(), 103)

    def test_response_id_links_a_resumed_transcript_across_scans(self):
        turn = dict(step_index=2, source="MODEL", response_id="example", input_tokens=10)
        self.transcript(turn, cid="original")
        self.scan()
        self.transcript(turn, dict(turn, step_index=3, response_id="other"), cid="resumed")
        self.scan()
        self.assertEqual(set(self.rows()), {"antigravity:original:2", "antigravity:resumed:3"})
        self.assertEqual(self.tokens(), 20)

    def test_unidentified_retry_appearing_in_both_tables(self):
        first, other = usage(b""), pb((2, 6))
        step = pb((9, first), (28, pb((2, first))), (28, pb((2, other))))
        self.store([(8, 15, 3, step)], [gen(8, first, first, other)])
        self.scan()
        self.assertEqual(self.tokens(), 109)

    def test_transcript_only_copy_cannot_erase_database_cache_writes(self):
        self.store(gens=[gen(8, usage())])
        self.scan()
        self.transcript(dict(step_index=8, source="MODEL", input_tokens=5, cache_read_tokens=80,
                             output_tokens=11), root="b")
        self.scan()
        self.assertEqual(self.tokens(), 103)

    def test_two_distinct_responses_for_one_step(self):
        self.transcript(dict(step_index=1, source="MODEL", response_id="earlier", input_tokens=20),
                        dict(step_index=1, source="MODEL", response_id="later", input_tokens=30))
        self.scan()
        self.assertEqual(self.tokens(), 50)
        self.assertEqual(len(self.rows()), 2)
        self.assertEqual(self.rows()["antigravity:c:1"]["input"], 30)

    def test_unreadable_database_does_not_erase_known_usage(self):
        self.transcript(dict(step_index=4, source="MODEL", output_tokens=11))
        path = self.store(gens=[gen(4, usage())])
        self.scan()
        path.write_bytes(b"not a database")
        self.scan()
        self.assertEqual(self.tokens(), 103)

    def test_unpacked_step_indices_and_generation_with_only_an_error(self):
        self.store(gens=[pb((1, pb((4, usage()))), (2, 3), (2, 4)), pb((5, b"error"))])
        self.scan()
        self.assertEqual(set(self.rows()), {"antigravity:c:3"})
