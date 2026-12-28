"""Only exercise Tally, regardless of other trackers on PATH."""
import json
import unittest

from contrib.compare.run import CASES, measure


class TestComparison(unittest.TestCase):
    def test_tally_counts(self):
        self.assertTrue(CASES)
        for case in CASES:
            with self.subTest(case=case.parent.name):
                expected = json.loads(case.read_text())
                self.assertTrue(expected["source"])
                self.assertEqual(measure(case, "Tally"), expected["tokens"], expected["why"])
