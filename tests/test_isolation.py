"""No test reads the logs of whoever runs it: they are large, and what fails would show their ids."""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


# For a program that is clicked in: it may open nothing, whatever it asks for and by whatever way.
NOTHING_OPENS = ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)(deny lsopen)"]


def past_the_recorder():
    """Where a link is handed to the system past whoever wraps the view: a test that clicks there opens a real page."""
    return [str(p.relative_to(ROOT)) for part in ("app", "mac", "ios", "shared") for p in sorted(ROOT.glob(part + "/**/*.swift"))
            if ".systemAction" in p.read_text(encoding="utf-8")]


READ = """
from pathlib import Path
from tally import db, ingest
path = Path(%r)
db.init_db(path)
ingest.ensure_fresh(force=True, db_path=path)
with db.open_db(path) as conn:
    print(*sorted(r[0] for r in conn.execute("SELECT id FROM events")))
"""


class Isolation(unittest.TestCase):
    def test_logs_of_whoever_runs_the_tests_are_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, env = Path(tmp), {k: v for k, v in os.environ.items() if k != "TALLY_RECONCILE"}
            for n, (name, folder) in enumerate({"HOME": ".claude", "CLAUDE_CONFIG_DIR": "", "XDG_CONFIG_HOME": "claude"}.items()):
                log = root / name / folder / "projects/p/s.jsonl"
                log.parent.mkdir(parents=True)
                log.write_text(json.dumps({"type": "assistant", "timestamp": "2026-12-01T00:00:00Z", "message": {
                    "id": "own_%d" % n, "model": "claude-opus-5-6", "usage": {"input_tokens": 1, "output_tokens": 1}}}) + "\n")
                env[name] = str(root / name)

            def read(first, to):
                done = subprocess.run([sys.executable, "-c", first + READ % str(root / to)], env=env, capture_output=True, text=True,
                                      cwd=Path(__file__).resolve().parents[1])
                self.assertEqual(done.returncode, 0, done.stderr)
                return done.stdout.split()

            self.assertEqual(read("", "a.db"), ["claude:own_0", "claude:own_1", "claude:own_2"])  # they can be found
            self.assertEqual(read("import tests", "b.db"), [])

    def test_every_program_a_test_builds_has_preferences_of_its_own(self):
        """Two with one name read and change the same ones, also in two runs at once or one after the other."""
        builds = [p for p in Path(__file__).parent.glob("test_*.py") if p.name != Path(__file__).name and "swiftc" in p.read_text(encoding="utf-8")]
        self.assertIn("test_app.py", [p.name for p in builds])
        self.assertEqual([p.name for p in builds if "own_name(" not in p.read_text(encoding="utf-8")], [])

    def test_no_test_opens_a_page_on_the_mac_it_runs_on(self):
        """A click on a link opens it in the browser of whoever runs the tests, again at every run."""
        self.assertEqual(past_the_recorder(), [])
        texts = {p.name: p.read_text(encoding="utf-8") for p in Path(__file__).parent.glob("test_*.py") if p.name != Path(__file__).name}
        clicks = [n for n, text in texts.items() if re.search(r"sendEvent\(|performClick\(|CGEvent\(|AXUIElementPerformAction\(|accessibilityPerformPress\(", text)]
        self.assertIn("test_reports.py", clicks)
        self.assertEqual([n for n in clicks if r"environment(\.openURL, OpenURLAction" not in texts[n]], [])
        self.assertEqual([n for n in clicks if "*NOTHING_OPENS" not in texts[n]], [])


if __name__ == "__main__":
    unittest.main()
