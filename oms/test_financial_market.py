import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.financial_market import enrich, headlines, prices, scores

RSS = b"""<rss><channel><item><title>Profit rises</title><link>https://example.org/story</link>
<pubDate>Tue, 15 Dec 2026 11:00:00 GMT</pubDate></item></channel></rss>"""


class MarketTest(unittest.TestCase):
    def test_target_and_story_match(self):
        item = headlines(RSS, "AAPL", {})[0]
        self.assertFalse(item["modeled"])
        self.assertEqual(item["score"], 1)
        row = dict(item_id=item["item_id"], target="AAPL", p_negative=.75, p_neutral=.15,
                   p_positive=.1, model="fixture-v1")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "scores.jsonl"
            with patch.dict(os.environ, NEWSENT_SCORES_PATH=str(path)):
                path.write_text(json.dumps(row))
                scored = headlines(RSS, "AAPL", scores("AAPL"))[0]
                self.assertAlmostEqual(scored["score"], -.65)
                self.assertTrue(scored["modeled"])
                self.assertFalse(scores("MSFT"))
                path.write_text(json.dumps(dict(row, p_negative=2)))
                self.assertFalse(scores("AAPL"))

    def test_missing_words_and_unsafe_links(self):
        self.assertIsNone(headlines(RSS.replace(b"Profit rises", b"Annual meeting"), "AAPL", {})[0]["score"])
        self.assertFalse(headlines(RSS.replace(b"https:", b"javascript:"), "AAPL", {}))

    @patch.dict(os.environ, {"NEWSENT_TONE_MODEL": ""})
    def test_inference_guards(self):
        with (tempfile.NamedTemporaryFile() as csv, patch.dict(os.environ, {"NEWSENT_TRAINING_CSV": csv.name}),
            patch("app.financial_market.trained") as train,
              patch("app.financial_market.scores", return_value={}) as imported):
            train.return_value = (None, 0, {"MSFT"})
            self.assertEqual(enrich(RSS, "AAPL")[1], "unknown target")
            train.return_value = (None, 9999999999, {"AAPL"})
            self.assertEqual(enrich(RSS, "AAPL")[1], "no eligible stories")
            train.side_effect = ImportError()
            items, status = enrich(RSS, "AAPL")
            self.assertEqual(status, "unavailable")
            self.assertFalse(items[0]["modeled"])
            imported.return_value = {items[0]["item_id"]: (-.5, "imported")}
            self.assertEqual(enrich(RSS, "AAPL")[0][0]["method"], "imported")

    def test_quote(self):
        data = dict(meta=dict(symbol="ABC", currency="USD", regularMarketPrice=12, regularMarketTime=3),
                    timestamp=[1, 2, 3], indicators=dict(quote=[dict(close=[11, None, 12])]))
        raw = json.dumps(dict(chart=dict(result=[data])))
        self.assertEqual(prices(raw, "ABC")["points"], [(1, 11), (3, 12)])
        with self.assertRaises(ValueError):
            prices(raw, "XYZ")


if __name__ == "__main__":
    unittest.main()
