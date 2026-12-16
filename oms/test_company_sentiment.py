import os
import unittest
from unittest.mock import patch

from app.company_sentiment import analyze, history, mention


class CompanyTest(unittest.TestCase):
    def test_explicit_target(self):
        title = "Apple rises while Microsoft falls"
        self.assertEqual(mention(title, "AAPL", "Apple Inc."), "Apple rises")
        self.assertEqual(mention(title, "MSFT", "Microsoft Corp."), "Microsoft falls")
        self.assertIsNone(mention("Pineapple and AAPLX", "AAPL", "Apple Inc."))
        self.assertIsNone(mention("A new deal", "A", "Agilent Technologies"))

    @patch.dict(os.environ, {"FINBERT_DIR": "fixture"}, clear=True)
    @patch("app.finbert.classify", side_effect=RuntimeError)
    def test_fallback_and_evidence(self, classify):
        row = dict(title="Apple rises while Microsoft falls", modeled=True, method="target",
                   score=.6, published=100, item_id="id", url="https://example.org")
        data = dict(symbol="AAPL", quote=dict(name="Apple Inc."), fetched=200, stories=[row])
        analyze(data)
        classify.assert_called_once_with(["Apple rises"])
        self.assertTrue(data["finbert_unavailable"])
        self.assertEqual(row["company_score"], .6)
        first, second, third = data["relationships"]
        self.assertEqual(first["target"], second["source"])
        self.assertEqual(second["target"], third["source"])
        self.assertEqual(first["review"], "proposed")

    def test_weekend_and_pending(self):
        day = 86400
        points = [(day, 80), (4*day, 100), (5*day, 110)]
        stories = [dict(published=t, item_id=str(t), company_score=v)
                   for t, v in [(day, 1), (4*day-1, 0), (4*day, -1), (6*day, 1)]]
        rows = history(points, stories, 5*day)
        self.assertEqual([r["score"] for r in rows], [.5, -1])
        self.assertIsNone(rows[0]["move"])
        self.assertAlmostEqual(history(points, stories, 6*day)[0]["move"], 10)
        self.assertIsNone(rows[-1]["move"])


if __name__ == "__main__":
    unittest.main()
