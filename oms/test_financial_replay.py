import json
import unittest
from copy import deepcopy

from financial_replay import SAMPLE, replay, score


class HistoricalLinks(unittest.TestCase):
    def setUp(self):
        self.pack = json.loads(SAMPLE.read_text(encoding="utf-8"))
        self.march = "2026-03-15T00:00:00Z"

    def test_frozen_cases(self):
        report = score(self.pack)
        self.assertEqual(report["cases"], 30)
        self.assertEqual(report["differences"], [])
        self.assertEqual(report["sha256"], "09903ff9797cb902363335786833cb01d71a09210c78bb7d4bae7461c87ed816")

    def test_replay_is_independent_of_order_and_later_corrections(self):
        before = deepcopy(self.pack)
        before["facts"] = [r for r in before["facts"] if r["available"] <= self.march]
        expected = replay(before, "story-1", self.march)
        self.pack["facts"].reverse()
        self.pack["facts"].append(self.pack["facts"][-1])
        self.assertEqual(replay(self.pack, "story-1", self.march), expected)

    def test_exclude_missing_evidence_and_future_knowledge(self):
        for key in ("review", "evidence", "license", "seen", "available", "published", "reviewed"):
            with self.subTest(key=key):
                sample = deepcopy(self.pack)
                sample["facts"][0].pop(key)
                self.assertFalse(replay(sample, "story-1", self.march)["links"])
        self.assertFalse(replay(self.pack, "story-1", "2026-03-09T23:59:59.999999Z")["links"])
        with self.assertRaises(ValueError):
            replay(self.pack, "story-1", self.march, "2026-03-16T00:00:00Z")

    def test_scorer_detects_wrong_issuer_and_future_disclosure(self):
        wrong = deepcopy(self.pack)
        wrong["facts"][0]["target"] = "issuer-B"
        self.assertTrue(score(wrong)["differences"])
        self.pack["facts"][0]["available"] = "2026-03-20T00:00:00Z"
        self.assertIn("original 03-15", [d["case"] for d in score(self.pack)["differences"]])


if __name__ == "__main__":
    unittest.main()
