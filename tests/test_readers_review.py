"""What the review of the new readers reproduced, with invented data."""

import gzip
import json
import unittest
from contextlib import closing
from unittest import mock

from tally import collect, config, db, hub
from tally.ingest import cline_family, gemini_cli, kimi, opencode, qwen_code, utils

from tests.test_cli_readers import Case, api_req, jsonl, opencode_db, reply, write_json

T = 1_790_000_000_000


class TwoMachines(Case):
    """Both machines counted a history with the released Tally; then one after the other is updated."""

    def machine(self, name):
        path = self.tmp / (name + ".db")
        db.init_db(path)
        conn = db.open_db(path)
        self.addCleanup(conn.close)
        return conn

    def released(self, run, source, old_id):
        """A machine as the released Tally left it: the calls of `run`, under the ids it made."""
        scratch = self.machine("scratch")
        run(scratch)
        rows = [tuple(r) for r in scratch.execute("SELECT %s FROM events" % db.EVENT_COLUMNS)]
        scratch.execute("DELETE FROM events")
        scratch.execute("DELETE FROM meta")
        scratch.commit()
        return [(old_id(n, row), *row[1:]) for n, row in enumerate(rows)]

    def push(self, conn, device):
        rows = [list(r) for r in conn.execute("SELECT %s FROM events WHERE dirty=1" % db.EVENT_COLUMNS)]
        with closing(db.open_db()) as central, central:  # one connection for each request, as the hub does
            hub.store_push(central, {"v": 1, "device": device, "events": rows, "sessions": []})
        conn.execute("UPDATE events SET dirty=0")

    def total(self):
        with closing(db.open_db()) as central:
            sql = "SELECT SUM(input+cache_read+cache_write+output) FROM events WHERE calls<>0"
            return central.execute(sql).fetchone()[0]

    def check(self, run, source, old_id):
        # `hub.init_storage` turns this process into the hub: its prices, its time zone. Back to this machine's after.
        self.addCleanup(config.set_data_dir, config.DATA)
        old = self.released(run, source, old_id)
        for order in (("b", "a"), ("a", "b")):
            with self.subTest(order=order), mock.patch.object(config, "SENDERS", ("a", "b")), \
                    mock.patch.object(config, "DB_PATH", self.tmp / ("hub-%s.db" % order[0])):
                hub.init_storage()
                machines = {}
                for name in ("a", "b"):
                    conn = machines[name] = self.machine(order[0] + name)
                    db.insert_events(conn, old)
                    db.keep_rows(conn)
                    self.push(conn, name)
                before = self.total()
                self.assertTrue(before)
                for name in order:
                    run(machines[name])
                    self.push(machines[name], name)
                    self.assertEqual(self.total(), before)

    def test_cline_keeps_the_released_ids(self):
        root = self.tmp / "ext/tasks"
        write_json(root / "task1/ui_messages.json", [api_req(T, 1000), api_req(T + 5, 2000)])
        self.check(lambda conn: cline_family.ingest(conn, cline_dirs=[root]), "cline",
                   lambda n, row: "cline:task1:%d-%d" % (row[9], n))

    def test_gemini_keeps_the_released_ids(self):
        root = self.tmp / ".gemini"
        jsonl(root / "tmp/p/chats/session-old-abcd.jsonl", [
            {"sessionId": "abcd-1234", "startTime": "2026-12-01T10:00:00.000Z"}, gem("m1", 100), gem("m2", 35)])
        self.check(lambda conn: gemini_cli.ingest(conn, gemini_root=root, qwen_root=self.tmp / "none"), "gemini_cli",
                   lambda n, row: "gemini_cli:session-old-abcd:m%d" % (n + 1))


class NothingLeft(unittest.TestCase):
    def test_the_hub_of_two_machines_leaves_the_prices_to_the_next_test(self):
        # A hub holds its own prices for as long as its process runs: a price saved by a later test was not read.
        result = unittest.TestResult()
        TwoMachines("test_cline_keeps_the_released_ids").run(result)
        self.assertEqual((result.errors, result.failures), ([], []))
        self.assertIsNone(config._HUB_PRICES)
        self.assertFalse(config.CONFIG.get("collected"))


def gem(mid, inp, **extra):
    return dict({"id": mid, "timestamp": "2026-12-01T10:00:00.000Z", "type": "gemini", "model": "gemini-3-pro",
                 "tokens": {"input": inp, "output": 0}}, **extra)


class GeminiTest(Case):
    def run_gemini(self):
        return gemini_cli.ingest(self.conn, gemini_root=self.tmp / ".gemini", qwen_root=self.tmp / "none")

    def test_a_log_rewritten_to_nothing_takes_nothing_back(self):
        log = self.tmp / ".gemini/tmp/p/chats/session-old-abcd.jsonl"
        head = {"sessionId": "abcd-1234", "startTime": "2026-12-01T10:00:00.000Z"}
        db.insert_events(self.conn, [db.make_event(
            "gemini_cli:session-old-abcd:m1", "gemini_cli", "session-old-abcd", "Gemini CLI", "google", "gemini-3-pro",
            "turn", T, 135, 0, 0, 0)])
        db.keep_rows(self.conn)
        jsonl(log, [head, {"$set": {"messages": []}}])
        self.run_gemini()
        self.assertEqual(self.usage("gemini_cli"), [(135, 0, 0, 0)])

    def test_a_bad_number_skips_its_row_only(self):
        jsonl(self.tmp / ".gemini/tmp/p/chats/session-a.jsonl",
              [gem("m1", "many"), gem("m2", float("inf")), gem("m3", 7, tokens=[1]), gem("m4", 5)])
        self.run_gemini()
        self.assertEqual(self.usage("gemini_cli"), [(5, 0, 0, 0)])

    def test_a_file_over_the_size_limit_is_left_alone(self):
        path = self.tmp / ".gemini/tmp/p/chats/session-a.json"
        write_json(path, {"sessionId": "s", "messages": [gem("m1", 5)]})
        self.run_gemini()
        write_json(path, {"sessionId": "s", "messages": [gem("m1", 5), gem("m2", 6)], "pad": "x" * 2000})
        with mock.patch.object(utils, "MAX_JSON_BYTES", 1000):
            self.run_gemini()
        self.assertEqual(self.usage("gemini_cli"), [(5, 0, 0, 0)])

    def test_only_a_summary_is_a_title(self):
        jsonl(self.tmp / ".gemini/tmp/p/chats/session-a.jsonl",
              [{"sessionId": "s", "title": "please mail bob@example.com"}, gem("m1", 5)])
        self.run_gemini()
        self.assertEqual({t for t, _ in self.sessions("gemini_cli").values()}, {""})


class ClineTest(Case):
    def test_the_folder_comes_from_the_tools_record_never_from_a_message(self):
        typed = "<task>Current Working Directory (FIRSTcline@example.org) Files</task>\n\n" \
            "<environment_details>\n# Current Working Directory (/typed/by/hand) Files\n</environment_details>"
        for n, source in enumerate(("cline", "roo_code", "kilo_code", "zoo_code")):
            write_json(self.tmp / source / ("tasks/t%d/ui_messages.json" % n), [api_req(T + n, request=typed)])
        folders = {"cline": "cline_dirs", "roo_code": "roo_dirs", "kilo_code": "kilo_dirs", "zoo_code": "zoo_dirs"}
        cline_family.ingest(self.conn, **{arg: [self.tmp / source / "tasks"] for source, arg in folders.items()})
        for source in folders:
            self.assertEqual([p for _, p in self.sessions(source).values()], [""], source)

    def test_the_folder_of_the_history_record(self):
        ext = self.tmp / "ext"
        for sid in ("a", "b", "c"):
            write_json(ext / "tasks" / sid / "ui_messages.json", [api_req(T)])
        write_json(ext / "state/taskHistory.json", [
            {"id": "a", "cwdOnTaskInitialization": "/work/a"}, {"id": "b", "cwdOnTaskInitialization": "not/absolute"},
            {"id": "c", "cwdOnTaskInitialization": "/work/c\nand more"}])
        cline_family.ingest(self.conn, cline_dirs=[ext / "tasks"])
        self.assertEqual({k: v[1] for k, v in self.sessions("cline").items()}, {"a": "/work/a", "b": "", "c": ""})
        write_json(self.tmp / "roo/tasks/r/ui_messages.json", [api_req(T)])
        write_json(self.tmp / "roo/tasks/r/history_item.json", {"id": "r", "workspace": "C:\\work\\r"})
        cline_family.ingest(self.conn, roo_dirs=[self.tmp / "roo/tasks"])
        self.assertEqual(self.sessions("roo_code")["r"][1], "C:\\work\\r")

    def test_a_file_over_the_size_limit_is_left_alone(self):
        root = self.tmp / "ext/tasks"
        write_json(root / "t/ui_messages.json", [api_req(T, 1000)])
        cline_family.ingest(self.conn, cline_dirs=[root])
        before = self.usage("cline")
        write_json(root / "t/ui_messages.json", [api_req(T, 1), api_req(T + 1, 2, pad="x" * 2000)])
        with mock.patch.object(utils, "MAX_JSON_BYTES", 1000):
            cline_family.ingest(self.conn, cline_dirs=[root])
        self.assertEqual(self.usage("cline"), before)

    def test_a_bad_number_skips_its_row_only(self):
        root = self.tmp / "sessions"

        def msg(mid, inp):
            return {"id": mid, "role": "assistant", "ts": T, "metrics": {"inputTokens": inp, "outputTokens": 1}}

        write_json(root / "s/s.messages.json", {"messages": [msg("a", "x"), msg("b", float("inf")), msg("c", 5)]})
        cline_family.ingest(self.conn, cline_sessions_dirs=[root])
        self.assertEqual(self.usage("cline"), [(5, 0, 0, 1)])


class QwenTest(Case):
    stamp = "2026-12-01T10:00:00.000Z"

    def ledger(self, rid, model="qwen3-coder-plus", source="main"):
        return {"id": rid, "timestamp": self.stamp, "sessionId": "s1", "model": model, "authType": "openai",
                "source": source, "inputTokens": 1000, "outputTokens": 200, "cachedTokens": 600, "totalTokens": 1200}

    def chat(self, uuid, model="qwen3-coder-plus"):
        return {"uuid": uuid, "sessionId": "s1", "timestamp": self.stamp, "type": "assistant", "model": model,
                "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 200,
                                  "cachedContentTokenCount": 600, "totalTokenCount": 1200}}

    def run_on(self, ledger, chats):
        jsonl(self.tmp / "q/usage/token-usage-2026-12.jsonl", ledger)
        jsonl(self.tmp / "q/projects/p/chats/s1.jsonl", chats)
        qwen_code.ingest(self.conn, roots=[self.tmp / "q"])
        return len(self.events("qwen_code"))

    def test_another_model_is_another_call(self):
        self.assertEqual(self.run_on([self.ledger("u1", model="glm-4.6")], [self.chat("c1")]), 2)

    def test_a_sub_agents_line_is_not_the_main_reply(self):
        self.assertEqual(self.run_on([self.ledger("u1", source="explorer")], [self.chat("c1")]), 2)

    def test_a_reply_without_a_model_name_is_the_ledgers_call(self):
        reply = self.chat("c1")
        del reply["model"]
        self.assertEqual(self.run_on([self.ledger("u1")], [reply]), 1)

    def test_a_smaller_model_of_the_same_family_is_another_call(self):
        self.assertEqual(self.run_on([self.ledger("u1", model="gpt-5-mini")], [self.chat("c1", model="gpt-5")]), 2)

    def test_latest_is_the_same_model(self):
        ledger = [self.ledger("u1", model="claude-sonnet-4-5-20250929")]
        self.assertEqual(self.run_on(ledger, [self.chat("c1", model="claude-sonnet-4-5-latest")]), 1)

    def test_a_dated_model_name_is_the_same_call(self):
        ledger = [self.ledger("u1", model="vendor/qwen3-coder-plus-2025-09-23")]
        self.assertEqual(self.run_on(ledger, [self.chat("c1")]), 1)

    def test_the_answering_models_name_comes_from_the_chats_telemetry(self):
        telemetry = {"type": "system", "subtype": "ui_telemetry", "sessionId": "s1", "timestamp": self.stamp,
                     "systemPayload": {"uiEvent": {
                         "event.name": "qwen-code.api_response", "event.timestamp": self.stamp,
                         "model": "qwen3-coder-plus", "input_token_count": 1000, "output_token_count": 200,
                         "cached_content_token_count": 600}}}
        self.assertEqual(self.run_on([self.ledger("u1")], [telemetry, self.chat("c1", model="coder-model")]), 1)

    def test_a_bad_number_skips_its_row_only(self):
        bad = dict(self.ledger("u0"), inputTokens="many")
        worse = self.chat("c0")
        worse["usageMetadata"] = {"promptTokenCount": {"a": 1}}
        self.assertEqual(self.run_on([bad, self.ledger("u1")], [worse, self.chat("c1")]), 1)

    def test_a_branch_named_after_the_prompt_is_no_title(self):
        title = {"type": "system", "subtype": "custom_title", "sessionId": "s1",
                 "systemPayload": {"customTitle": "mail bob@example.com (Branch 2)", "titleSource": "auto"}}
        self.run_on([self.ledger("u1")], [title])
        self.assertEqual(self.sessions("qwen_code")["s1"][0], "")


class KimiTest(Case):
    def record(self, inp=10, t=T):
        return {"type": "usage.record", "model": "kimi-code/k", "time": t,
                "usage": {"inputOther": inp, "output": 20, "inputCacheRead": 300, "inputCacheCreation": 7}}

    def session(self, name, records, **info):
        folder = self.tmp / "sessions/wd" / name
        jsonl(folder / "agents/main/wire.jsonl", records)
        write_json(folder / "state.json", info)

    def run_kimi(self):
        kimi.ingest(self.conn, roots=[self.tmp / "sessions"])

    def test_two_sessions_with_the_same_numbers_are_two_calls(self):
        self.session("s1", [self.record()])
        self.session("s2", [self.record()])
        self.run_kimi()
        self.assertEqual(len(self.events("kimi")), 2)

    def test_a_forks_copies_are_the_originals_calls(self):
        marker = {"type": "forked", "agentId": "main", "time": T + 100}
        # the fork of a fork, read before and without its grandparent
        self.session("a3", [self.record(1), marker, self.record(2, T + 1), marker, self.record(3, T + 2)],
                     forkedFrom="b2")
        self.session("b2", [self.record(1), marker, self.record(2, T + 1)], forkedFrom="c1")
        self.session("c1", [self.record(1)])
        self.run_kimi()
        self.assertEqual(sorted((r["input"], r["session"]) for r in self.events("kimi")),
                         [(1, "c1"), (2, "b2"), (3, "a3")])

    def test_a_bad_number_skips_its_row_only(self):
        self.session("s1", [self.record("many"), self.record(float("inf")), self.record(5)])
        jsonl(self.tmp / "sessions/h/old/wire.jsonl",
              [{"payload": {"message_id": "x", "token_usage": {"input_other": "many"}}},
               {"payload": {"message_id": "y", "token_usage": {"input_other": 6}}}])
        self.run_kimi()
        self.assertEqual(sorted(r["input"] for r in self.events("kimi")), [5, 6])

    def test_a_rewritten_old_log_takes_nothing_back(self):
        wire = self.tmp / "sessions/h/old/wire.jsonl"

        def status(mid, inp):
            return {"timestamp": T / 1000 + inp, "payload": {"message_id": mid, "token_usage": {"input_other": inp}}}

        jsonl(wire, [status("a", 1), status("b", 2)])
        self.run_kimi()
        jsonl(wire, [status("c", 3)])
        self.run_kimi()
        self.assertEqual(sorted(r["input"] for r in self.events("kimi")), [1, 2, 3])
        jsonl(wire, [status("d", 3)])  # the same call under another id
        self.run_kimi()
        self.assertEqual(sorted(r["input"] for r in self.events("kimi")), [1, 2, 3])

    def test_only_a_title_somebody_gave(self):
        self.session("s1", [self.record()], title="mail bob@example.com", titleKind="generated")
        self.session("s2", [self.record()], title="Fork: mail bob@example.com", titleKind="custom")
        self.session("s3", [self.record()], title="Named", titleKind="custom")
        write_json(self.tmp / "sessions/h/old/metadata.json", {"title": "mail bob@example.com"})
        jsonl(self.tmp / "sessions/h/old/wire.jsonl", [{"payload": {"token_usage": {"input_other": 6}}}])
        self.run_kimi()
        self.assertEqual(sorted(t for t, _ in self.sessions("kimi").values()), ["", "", "", "Named"])


class OpenCodeFamilyTest(Case):
    def test_a_message_file_over_the_size_limit_is_left_alone(self):
        storage = self.tmp / "storage"
        write_json(storage / "message/s/m.json", {"id": "m", "role": "assistant", "tokens": {"input": 13},
                                                  "time": {"created": T}, "pad": "x" * 2000})
        with mock.patch.object(utils, "MAX_JSON_BYTES", 1000):
            opencode.ingest(self.conn, storage_dir=storage)
        self.assertEqual(self.events("opencode"), [])
        opencode.ingest(self.conn, storage_dir=storage)  # read once the limit allows it
        self.assertEqual(self.total(), 13)


    def read(self, path, fn=opencode.ingest):
        fn(self.conn, db_path=path)

    def sql(self, path, statement, *args):
        import sqlite3

        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute(statement, args)

    def total(self, source="opencode"):
        return sum(r["input"] for r in self.events(source))

    def one(self, mid, sid, inp, t=T):
        return mid, sid, "assistant", t, {"tokens": {"input": inp}}

    def test_no_title_that_is_a_message(self):
        for source, fn in (("kilo_cli", opencode.ingest_kilo), ("micode", opencode.ingest_micode)):
            path = self.tmp / (source + ".db")
            opencode_db(path, sessions=[(source, T)], messages=[("m" + source, source, T + 1, reply(T + 1))])
            self.read(path, fn)
            self.assertEqual(self.sessions(source)[source][0], "")
        path = self.tmp / "opencode.db"
        opencode_db(path, sessions=[("cut", T), ("goal", T), ("named", T)],
                    messages=[("u1", "cut", T, {"role": "user"}), ("r1", "cut", T + 1, reply(T + 1)),
                              ("r2", "named", T + 2, reply(T + 2))],
                    v2=[("u2", "goal", "user", T, {"text": "mail  bob@example.com the whole plan"}),
                        ("r3", "goal", "assistant", T + 3, {"tokens": {"input": 1}})],
                    parts=[("p1", "u1", {"type": "text", "text": "\"mail bob@example.com about the plan we made\""})])
        self.sql(path, "UPDATE session SET title=? WHERE id='cut'", "\"mail bob@example.com about...")
        self.sql(path, "UPDATE session SET title=? WHERE id='goal'", "mail bob@example.com the…")
        self.read(path)
        titles = self.sessions("opencode")
        self.assertEqual([titles[s][0] for s in ("cut", "goal", "named")], ["", "", "Named"])

    def test_one_database_named_by_two_tools_is_read_once(self):
        data = self.tmp / "data"
        opencode_db(data / "opencode.db", sessions=[("s", T)], messages=[("m", "s", T + 1, reply(T + 1))])
        env = {"OPENCODE_DATA_DIR": str(data), "KILO_DB": str(data / "opencode.db"), "OPENCODE_DB": "",
               "TALLY_OPENCODE_DB": "", "MIMOCODE_DB": "", "MIMOCODE_HOME": ""}
        with mock.patch.dict("os.environ", env), mock.patch.object(opencode, "platform_data_candidates",
                                                                    lambda *a: []):
            opencode.ingest_kilo(self.conn)
            opencode.ingest(self.conn)
            opencode.ingest_micode(self.conn)
        self.assertEqual((len(self.events("opencode")), len(self.events("kilo_cli"))), (1, 0))

    def test_one_message_has_one_id_in_both_stores(self):
        storage = self.tmp / "storage"
        write_json(storage / "message/s/m.json",
                   {"id": "m", "sessionID": "s", "role": "assistant", "tokens": {"input": 13}, "time": {"created": T}})
        db.insert_events(self.conn, [db.make_event(
            "opencode:json:m", "opencode", "s", "OpenCode", "opencode", "unknown", "turn", T, 13, 0, 0, 0)])
        db.keep_rows(self.conn)
        opencode.ingest(self.conn, storage_dir=storage)
        self.assertEqual([(r["id"], r["input"]) for r in self.events("opencode")], [("opencode:msg:m", 13)])

    def test_details_that_arrive_after_the_total_is_gone(self):
        path = self.tmp / "opencode.db"
        opencode_db(path)
        self.sql(path, "CREATE TABLE session_v2(id TEXT, title TEXT, directory TEXT, model TEXT, tokens_input INT,"
                       " tokens_output INT, tokens_reasoning INT, tokens_cache_read INT, tokens_cache_write INT,"
                       " time_created INT)")
        self.sql(path, "INSERT INTO session_v2 VALUES ('s','','','{}',20,0,0,0,0,?)", T)
        self.read(path)
        self.assertEqual(self.total(), 20)
        opencode_db(path, v2=[self.one("m", "s", 20)])
        self.sql(path, "UPDATE session_v2 SET tokens_input=0")
        self.read(path)
        self.assertEqual(self.total(), 20)

    def test_a_released_rest_row_keeps_its_share_when_the_total_is_gone(self):
        path = self.tmp / "opencode.db"
        opencode_db(path, v2=[self.one("m", "s", 60)])
        self.sql(path, "CREATE TABLE session_v2(id TEXT, title TEXT, directory TEXT, model TEXT, tokens_input INT,"
                       " tokens_output INT, tokens_reasoning INT, tokens_cache_read INT, tokens_cache_write INT,"
                       " time_created INT)")
        self.sql(path, "INSERT INTO session_v2 VALUES ('s','','','{}',0,0,0,0,0,?)", T)
        # 100 in all, as the released Tally left it: the reply and the rest of the total.
        db.insert_events(self.conn, [
            db.make_event(i, "opencode", "s", "OpenCode", "opencode", "unknown", "turn", T, n, 0, 0, 0)
            for i, n in (("opencode:msg:m", 60), ("opencode:s", 40))])
        db.keep_rows(self.conn)
        self.read(path)
        self.assertEqual(self.total(), 100)

    def test_the_original_of_a_copy_that_was_read_first(self):
        path = self.tmp / "opencode.db"
        opencode_db(path, sessions=[("s", T - 10), ("child", T + 100)],
                    v2=[self.one("copy", "child", 10), self.one("later", "s", 8, T + 200)])
        self.read(path)
        self.assertEqual(self.total(), 18)
        opencode_db(path, v2=[self.one("original", "s", 10)])
        self.read(path)
        self.assertEqual(self.total(), 18)

    def test_a_late_correction_in_an_old_session(self):
        path = self.tmp / "opencode.db"
        opencode_db(path, sessions=[("old", T - 10), ("new", T - 10)],
                    v2=[self.one("a", "old", 10, T), self.one("b", "new", 8, T + 500)])
        self.read(path)
        self.sql(path, "UPDATE session_message SET data=?, time_updated=? WHERE id='a'",
                 json.dumps({"tokens": {"input": 20}}), T + 100)
        self.read(path)
        self.assertEqual(self.total(), 28)

    def test_a_bad_number_skips_its_row_only(self):
        path = self.tmp / "opencode.db"
        opencode_db(path, sessions=[("s", T - 10)],
                    v2=[self.one("a", "s", "many"), self.one("b", "s", 1e400), ("c", "s", "assistant", T, [1]),
                        self.one("d", "s", 5)])
        self.read(path)
        self.assertEqual(self.total(), 5)


class PackedRequestTest(Case):
    """Words planted in messages, tool results, accounts and file contents: none of them leaves the machine."""

    W = "PLANTEDWORD"

    def plant(self):
        w, tmp = self.W, self.tmp
        said = "Current Working Directory (%s@example.org) %s" % (w, w)
        account = {"email": w + "@example.org", "name": w}
        block = [{"type": "text", "text": said}]
        tool = {"type": "tool_result", "content": w, "model": w, "cwd": "/" + w, "title": w, "file": {"text": w}}

        for source in ("cline", "roo", "kilo", "zoo"):
            task = tmp / source / "tasks/t1"
            write_json(task / "ui_messages.json", [
                {"ts": T - 2, "type": "say", "say": "text", "text": said},
                {"ts": T - 1, "type": "say", "say": "tool", "text": json.dumps(tool)},
                api_req(T, request="<task>%s</task>\n\n<environment_details>\n%s\n</environment_details>" % (said, said),
                        account=account)])
            write_json(task / "history_item.json", {"id": "t1", "task": said, "workspace": "/work/x", "account": account})
            write_json(task.parent.parent / "state/taskHistory.json", [
                {"id": "t1", "task": said, "cwdOnTaskInitialization": "/work/x", "account": account}])
            write_json(task / "api_conversation_history.json", [{"role": "user", "content": block}])
        write_json(tmp / "cs/s/s.json", {"cwd": "/work/x", "prompt": said, "metadata": {"title": said}, "user": account})
        write_json(tmp / "cs/s/s.messages.json", {"messages": [
            {"id": "u", "role": "user", "ts": T, "content": block},
            {"id": "a", "role": "assistant", "ts": T + 1, "content": [tool], "account": account,
             "metrics": {"inputTokens": 3, "outputTokens": 1}}]})

        jsonl(tmp / ".gemini/tmp/p/chats/session-a.jsonl", [
            {"sessionId": "g", "title": said, "account": account},
            {"id": "u", "type": "user", "content": said},
            gem("m", 5, content=said, toolCalls=[tool], account=account)])
        write_json(tmp / ".gemini/tmp/p/logs.json", [{"message": said}])

        jsonl(tmp / "q/usage/token-usage-2026-12.jsonl", [
            {"id": "u", "sessionId": "q", "timestamp": "2026-12-01T10:00:00.000Z", "model": "qwen3", "inputTokens": 9,
             "outputTokens": 1, "totalTokens": 10, "account": account, "prompt": said}])
        jsonl(tmp / "q/projects/p/chats/q.jsonl", [
            {"uuid": "1", "sessionId": "q", "type": "user", "cwd": "/work/x", "message": {"parts": [{"text": said}]}},
            {"uuid": "2", "sessionId": "q", "type": "tool_result", "toolCallResult": tool, "account": account}])

        usage = {"inputOther": 1, "output": 2, "inputCacheRead": 3, "inputCacheCreation": 4}
        folder = tmp / "k/sessions/wd/s1"
        jsonl(folder / "agents/main/wire.jsonl", [
            {"type": "turn.prompt", "input": block, "model": w},
            {"type": "context.append_message", "message": {"role": "tool", "content": [tool]}},
            {"type": "usage.record", "model": "kimi-code/k", "time": T, "usage": usage, "note": said}])
        write_json(folder / "state.json", {"cwd": "/work/x", "title": said, "titleKind": "generated",
                                           "lastPrompt": said, "account": account})
        jsonl(tmp / "k/sessions/h/old/wire.jsonl", [
            {"message": {"type": "TurnBegin", "payload": {"user_input": said}}},
            {"message": {"type": "ToolResult", "payload": {"return_value": tool}}},
            {"message": {"type": "StatusUpdate", "payload": {"message_id": "m", "token_usage": {"input_other": 6}}}}])
        write_json(tmp / "k/sessions/h/old/metadata.json", {"title": said, "name": said, "account": account})

        for source in ("opencode", "kilo_cli", "micode"):
            path = tmp / (source + ".db")
            data = dict(reply(T + 1), content=said, account=account)
            opencode_db(path, sessions=[("v1", T)], messages=[("u", "v1", T, {"role": "user", "summary": said}),
                                                              ("a", "v1", T + 1, data)],
                        v2=[("u2", "v1", "user", T, {"text": said}),
                            ("a2", "v1", "assistant", T + 2, {"tokens": {"input": 1}, "content": [tool]})],
                        parts=[("p", "u", {"type": "text", "text": said}), ("t", "a", tool)])
            with closing(__import__("sqlite3").connect(path)) as conn, conn:
                conn.execute("UPDATE session SET title=?", (said[:50] + "...",))
        old = tmp / "storage"
        write_json(old / "session/p/j.json", {"id": "j", "title": said, "directory": "/work/x", "account": account})
        write_json(old / "message/j/m.json", {"id": "jm", "sessionID": "j", "role": "assistant", "content": said,
                                              "tokens": {"input": 2}, "time": {"created": T}, "account": account})
        write_json(old / "part/jm/p.json", tool)

    def test_none_of_the_planted_words_is_sent(self):
        self.plant()
        t = self.tmp
        cline_family.ingest(self.conn, cline_dirs=[t / "cline/tasks"], roo_dirs=[t / "roo/tasks"],
                            kilo_dirs=[t / "kilo/tasks"], zoo_dirs=[t / "zoo/tasks"], cline_sessions_dirs=[t / "cs"])
        gemini_cli.ingest(self.conn, gemini_root=t / ".gemini", qwen_root=t / "none")
        qwen_code.ingest(self.conn, roots=[t / "q"])
        kimi.ingest(self.conn, roots=[t / "k/sessions"])
        opencode.ingest(self.conn, db_path=t / "opencode.db")
        opencode.ingest_kilo(self.conn, db_path=t / "kilo_cli.db")
        opencode.ingest_micode(self.conn, db_path=t / "micode.db")
        opencode.ingest(self.conn, storage_dir=t / "storage")

        events = collect._pending(self.conn, "events", db.EVENT_COLUMNS, 0)
        sessions = collect._pending(self.conn, "sessions", collect.SESSION_COLUMNS, 0)
        self.assertEqual(
            {r[2] for r in events},
            {"cline", "roo_code", "kilo_code", "zoo_code", "gemini_cli", "qwen_code", "kimi", "opencode", "kilo_cli",
             "micode"})
        sent = gzip.decompress(collect._pack("a", events, sessions)).decode()
        self.assertIn("/work/x", sent)
        self.assertNotIn(self.W, sent)


if __name__ == "__main__":
    unittest.main()
