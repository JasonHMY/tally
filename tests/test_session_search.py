"""The sessions are searched and sorted by the server, over all of them and before the list is cut off."""

import http.client
import io
import json
import socket
import threading
import time
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr
from unittest import mock
from urllib.parse import urlencode

from tally import hub

from tests.test_hub import HOST, OWNER, HubCase, batch

HOUR = 3_600_000


def call(n, hours_ago, tokens, reported=None, model="gpt-6.2-sol", agent="Codex", session=None, source="codex"):
    when = time.time_ns() // 10**6 - int(hours_ago * HOUR)
    return ["e%d" % n, source, "s%04d" % n if session is None else session, agent, "openai", model, "", "", "turn",
            when, tokens, 0, 0, 0, 5, reported, 1200, 100]


@unittest.skipUnless(os.name == "posix", "Unix socket required")
class SearchCase(unittest.TestCase):
    """A hub with nothing in it, as test_hub has it, without the tests that come with that one."""

    setUp, fetch, push = HubCase.setUp, HubCase.fetch, HubCase.push

    def many(self):
        """A thousand large conversations of an hour or two ago, and one small one that is the newest and the dearest."""
        calls = [call(n, 2, 10_000 + n, reported=0.01) for n in range(1000)] + [call(1000, 0.5, 1, reported=50.0)]
        sessions = [["codex", "s%04d" % n, "talk %d" % n, "/home/u/Developer/large"] for n in range(1000)]
        sessions.append(["codex", "s1000", "the newest one", "/home/u/Developer/small"])
        self.assertEqual(self.push(batch(*calls, sessions=sessions))[0], 200)

    def lists(self, **query):
        status, found = self.fetch("/api/overview?" + urlencode({"range": "7d", "lists": "1", **query}))
        self.assertEqual(status, 200, found)
        return found

    def labels(self, **query):
        return [x["label"] for x in self.lists(**query)["by_session"]]


class TestTheWholeList(SearchCase):
    def test_what_is_cut_off_is_still_found_and_comes_first(self):
        self.many()
        plain = self.lists()
        self.assertEqual((len(plain["by_session"]), plain["sessions_truncated"]), (1000, True))
        self.assertNotIn("the newest one", [x["label"] for x in plain["by_session"]])  # as before: the largest thousand

        found = self.lists(q="NEWEST", sort="tokens")
        self.assertEqual([x["label"] for x in found["by_session"]], ["the newest one"])
        self.assertEqual((found["sessions_matched"], found["sessions_returned"], found["sessions_truncated"]), (1, 1, False))
        self.assertEqual(found["totals"], plain["totals"])  # no number is another for a search

        for sort in ("last", "cost"):
            with self.subTest(sort):
                found = self.lists(sort=sort)
                self.assertEqual(found["by_session"][0]["label"], "the newest one")
                self.assertEqual((found["sessions_matched"], found["sessions_returned"], found["sessions_truncated"]), (1001, 1000, True))
        self.assertEqual(self.labels(sort="tokens"), [x["label"] for x in plain["by_session"]])
        self.assertEqual(self.labels(sort="nonsense"), self.labels(sort="tokens"))

        found = self.lists(q="large", sort="cost")  # by the project, all but one
        self.assertEqual((found["sessions_matched"], found["sessions_returned"]), (1000, 1000))
        self.assertFalse(found["sessions_truncated"])  # all were looked at, and all are there

    def test_nothing_found(self):
        self.many()
        found = self.lists(q="nowhere to be found", sort="last")
        self.assertEqual((found["by_session"], found["by_project"], found["sessions_matched"], found["sessions_returned"], found["sessions_truncated"]),
                         ([], [], 0, 0, False))

    def test_the_time_and_the_filters_come_first(self):
        calls = [call(1, 1, 10), call(2, 24 * 20, 20), call(3, 1, 30, agent="Claude Code", source="claude")]
        sessions = [["codex", "s0001", "alpha recent", ""], ["codex", "s0002", "alpha old", ""], ["claude", "s0003", "alpha other", ""]]
        self.assertEqual(self.push(batch(*calls, sessions=sessions))[0], 200)
        self.assertEqual(self.labels(q="alpha"), ["alpha other", "alpha recent"])
        self.assertEqual(self.labels(q="alpha", range="30d"), ["alpha other", "alpha old", "alpha recent"])
        self.assertEqual(self.labels(q="alpha", range="30d", agent="Codex"), ["alpha old", "alpha recent"])
        self.assertEqual(self.lists(q="alpha", device="nobody")["sessions_matched"], 0)

    def test_one_conversation_alone(self):
        """The page of a conversation asks for the lists of it alone, titled or not."""
        self.assertEqual(self.push(batch(call(1, 1, 10), call(2, 1, 20), sessions=[["codex", "s0001", "alpha", ""]]))[0], 200)
        for session in ("s0001", "s0002", "none"):
            for more in ({}, {"sort": "last"}):
                with self.subTest(session=session, **more):
                    found = self.lists(session=session, session_source="codex", **more)
                    self.assertEqual(len(found["by_session"]), 0 if session == "none" else 1)
                    self.assertNotIn("title", found)
                    self.assertEqual("sessions_matched" in found, bool(more))

    def test_without_the_new_words_the_answer_is_as_before(self):
        self.many()
        plain = self.lists()
        self.assertFalse({"sessions_matched", "sessions_returned"} & set(plain))
        for query in ({"lists": "0"}, {"lists": "0", "q": "newest", "sort": "cost"}):  # where there is no list, there is nothing to search
            found = self.lists(**query)
            self.assertFalse({"sessions_matched", "sessions_returned", "by_session", "by_project"} & set(found))


class TestWhatMatches(SearchCase):
    def setUp(self):
        super().setUp()
        calls = [call(1, 3, 10), call(2, 3.5, 20, model="claude-opus-5-6", agent="Claude Code", source="claude"),
                 call(3, 1, 30, model="unknown"), call(4, 4, 40)]
        sessions = [["codex", "s0001", "Café 𠮷野家 PLAN", "/home/u/Developer/Shop/web"],
                    ["claude", "s0002", "Ünïcode ＡＢＣ", "/home/u/Developer/garden"],
                    ["codex", "s0004", "", ""]]  # no title, no project
        self.assertEqual(self.push(batch(*calls, sessions=sessions))[0], 200)

    def test_the_fields_of_the_page(self):
        one = {"title": "plan", "project": "shop", "path": "~/developer/shop", "tool": "claude code", "model": "opus",
               "beyond the first plane": "𠮷野", "across two fields": "plan shop"}
        for name, words in one.items():
            with self.subTest(name):
                self.assertEqual(self.lists(q=words)["sessions_matched"], 1, words)
        self.assertEqual(self.lists(q="ÜNÏCODE")["sessions_matched"], 1)  # capitals of any alphabet
        self.assertEqual(self.lists(q="  plan  ")["sessions_matched"], 1)
        self.assertEqual(self.lists(q="吉野")["sessions_matched"], 0)  # another character

    def test_the_words_of_the_page_for_what_has_no_name(self):
        self.assertEqual(self.lists(q="没写型号", unnamed="没写型号")["sessions_matched"], 1)
        self.assertEqual(self.lists(q="not recorded", noproject="Not recorded")["sessions_matched"], 2)  # no title, or no row of it at all
        found = self.lists(q="not recorded", noproject="Not recorded")
        self.assertEqual([x["id"] for x in found["by_project"]], ["-"])

    def test_the_page_minds_accents_and_the_apps_do_not(self):
        for words in ("cafe", "unicode", "abc"):
            with self.subTest(words):
                self.assertEqual(self.lists(q=words)["sessions_matched"], 0)
                self.assertEqual(self.lists(q=words, loose="1")["sessions_matched"], 1)

    def test_projects_are_searched_and_sorted_too(self):
        projects = lambda **query: [x["label"] for x in self.lists(**query)["by_project"]]
        self.assertEqual(projects(sort="tokens", q="developer"), ["garden", "Shop"])
        self.assertEqual(projects(sort="last", q="developer"), ["Shop", "garden"])
        self.assertEqual(projects(q="GARDEN"), ["garden"])


class TestTheQueue(SearchCase):
    def held(self, pool, words):
        """A search for `words` that has begun and does not end before it is let go."""
        started, resume, build, begun = threading.Event(), threading.Event(), hub.analytics.build_overview, []

        def slow(conn, args, **kwargs):
            begun.append(args.get("q", [""])[0])
            if args.get("q") == [words]:
                started.set()
                resume.wait(5)
            return build(conn, args, **kwargs)

        patched = mock.patch.object(hub.analytics, "build_overview", slow)
        patched.start()
        self.addCleanup(patched.stop)
        waiting = pool.submit(self.fetch, "/api/overview?lists=1&range=all&q=" + words)
        self.addCleanup(resume.set)
        self.assertTrue(started.wait(3))
        return resume, waiting, begun

    def test_today_does_not_wait_behind_a_search(self):
        self.push(batch(call(1, 1, 10)))
        with ThreadPoolExecutor(max_workers=2) as pool:
            resume, waiting, _ = self.held(pool, "slow")
            try:
                self.assertEqual(pool.submit(self.fetch, "/api/overview?lists=0&range=today").result(2)[0], 200)
            finally:
                resume.set()
            self.assertEqual(waiting.result(5)[0], 200)

    def test_a_search_nobody_waits_for_any_more_is_not_added_up(self):
        self.push(batch(call(1, 1, 10)))
        with ThreadPoolExecutor(max_workers=2) as pool:
            resume, waiting, begun = self.held(pool, "first")
            try:
                with closing(socket.socket(socket.AF_UNIX)) as gone:  # typing on: the page asks, and takes it back
                    gone.connect(str(self.sock))
                    gone.sendall(("GET /api/overview?lists=1&range=all&q=passed HTTP/1.1\r\nHost: %s\r\nTailscale-User-Login: %s\r\n\r\n"
                                  % (HOST, OWNER)).encode())
                    time.sleep(0.2)
                last = pool.submit(self.fetch, "/api/overview?lists=1&range=all&q=last")
                time.sleep(0.2)
            finally:
                resume.set()
            self.assertEqual((waiting.result(5)[0], last.result(5)[0]), (200, 200))
        self.assertEqual(sorted(begun), ["first", "last"])

    def test_searches_do_not_push_out_what_every_page_asks_for(self):
        self.push(batch(call(1, 1, 10)))
        ready = ["/api/overview?lists=0&range=today", "/api/overview?lists=1&range=all"]
        for target in ready:
            self.fetch(target)
        for n in range(30):
            self.fetch("/api/overview?lists=1&range=all&q=w%d" % n)
        with mock.patch.object(hub.analytics, "build_overview", wraps=hub.analytics.build_overview) as built:
            for target in ready:
                self.fetch(target)
            self.assertEqual(built.call_count, 0)
        self.assertLessEqual(sum("&q=" in key[1] for key in self.server.cache), 2)

    def test_what_is_looked_for_is_in_no_log(self):
        self.push(batch(call(1, 1, 10)))
        said = io.StringIO()
        with redirect_stderr(said), mock.patch.object(hub.analytics, "build_overview", side_effect=RuntimeError("secretword")):
            try:
                status = self.fetch("/api/overview?lists=1&q=secretword")[0]
            except (http.client.HTTPException, json.JSONDecodeError):
                status = 500
        self.assertEqual(status, 500)
        self.assertNotIn("secretword", said.getvalue())


if __name__ == "__main__":
    unittest.main()
