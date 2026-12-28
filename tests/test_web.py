"""The sums the page makes itself: models to a company, days to a week. Needs node; the server has none and skips it."""

import shutil
import subprocess
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web/js"

SCRIPT = """
import assert from "node:assert/strict";
const { FIGURES, figureText, order, overTime, sumOf, sumOfBuckets, waitsInSpeed } = await import(process.argv[1] + "/figures.js");
const { fold } = await import(process.argv[1] + "/buckets.js");
(await import(process.argv[1] + "/i18n.js")).setLang("zh");

// times: output and ms after the first output, ms to it and how many calls, output and ms of whole calls
const fast = { cost: 1, tokens: 1010, calls: 1, input: 10, cache_read: 990, cache_write: 0, output: 10, times: [1000, 1000, 500, 1, 1000, 1500] };
const slow = { cost: 2, tokens: 3000, calls: 3, input: 1000, cache_read: 0, cache_write: 0, output: 30, unpriced: 5, times: [1000, 9000, 4500, 3, 1000, 13500] };
const both = sumOf([fast, slow]);
assert.equal(FIGURES.cost.of(both), 3);
assert.equal(both.unpriced, 5);
assert.equal(FIGURES.speed.of(both), 200); // all output over all the time, not the middle of 1000 and 111
assert.equal(FIGURES.first.of(both), 1250);
assert.equal(FIGURES.hit.of(both), 990 / 2000);

// No first output known: the whole time is used, and that is said.
const blind = sumOf([{ ...fast, times: [0, 0, 0, 0, 780, 10000] }]);
assert.equal(FIGURES.speed.of(blind), 78);
assert.equal(FIGURES.first.of(blind), null);
assert.ok(waitsInSpeed(blind) && !waitsInSpeed(both));
assert.equal(FIGURES.speed.of(sumOf([])), null);
assert.equal(figureText("first", 1250).replace(/\\s/, " "), "1.3 秒");

// 100 days become weeks, and nothing is lost.
const days = Array.from({ length: 100 }, (_, i) => {
  const key = new Date(Date.UTC(2026, 0, 1 + i)).toISOString().slice(0, 10);
  return { key, tokens: 1, cost: 1, cost_by_model: { m: 2 }, by_model: { m: 5 }, parts_by_model: { m: [1, 1, 2, 0, 2, 3] }, times_by_model: { m: [10, 100, 7, 1, 10, 107] } };
});
const { bars } = fold({ unit: "day", buckets: days });
assert.ok(bars.length < 100);
const all = sumOfBuckets(bars.flatMap((b) => b.buckets), ["m", "gone"]);
assert.deepEqual([all.cost, all.tokens, all.calls, all.cache_read, all.unpriced, all.times[0], all.times[3]], [200, 500, 100, 200, 300, 1000, 100]);

// Nothing out of the cache is 0 %, free is $0, and a model without a price has no value at all.
assert.equal(FIGURES.hit.of(sumOf([{ ...slow }])), 0);
assert.equal(FIGURES.cost.of(sumOf([{ tokens: 5 }])), 0);
assert.equal(FIGURES.cost.of(sumOf([{ tokens: 5, unpriced: 5 }])), null);
const up = [30, null, 0, 10].map((n) => ({ sum: { cost: n || 0, unpriced: n === null ? 1 : 0 } })).sort(order("cost", true)).map((x) => FIGURES.cost.of(x.sum));
assert.deepEqual(up, [0, 10, 30, null]);

// One line shows one kind of speed: an hour without a known first output is left out of it.
const row = (key, times) => ({ key, last: key, buckets: [{ by_model: { m: 1 }, cost_by_model: {}, parts_by_model: { m: [1, 0, 0, 0, 0, 0] }, times_by_model: { m: times } }] });
const line = [row("a", [100, 1000, 5, 1, 100, 2000]), row("b", [0, 0, 0, 0, 100, 25000])];
assert.deepEqual(overTime("speed", line, ["m"]).map((x) => x.n), [100, null]);
assert.deepEqual(overTime("speed", line.slice(1), ["m"]).map((x) => x.n), [4]);
"""


@unittest.skipUnless(shutil.which("node"), "no node here")
class WebTests(unittest.TestCase):
    def test_every_script_parses(self):
        for file in sorted(WEB.rglob("*.js")):
            done = subprocess.run(["node", "--input-type=module", "--check"], input=file.read_text(), capture_output=True, text=True, timeout=20)
            self.assertEqual(done.returncode, 0, "%s\n%s" % (file.name, done.stderr))

    def test_sums(self):
        run = subprocess.run(["node", "--input-type=module", "-e", SCRIPT, WEB.as_uri()], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)


if __name__ == "__main__":
    unittest.main()
