import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.market_archive import DAY, collect, report, walk


class ArchiveTest(unittest.TestCase):
    def test_first_observation_is_immutable(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, MARKET_DB=str(Path(folder)/"prices.db")):
            story = dict(title="Apple reports", published=DAY, url="https://example.org")
            snap = dict(symbol="AAPL", quote=dict(points=[(DAY, 100), (4*DAY, 90)]), stories=[story])
            with patch("app.market_archive.time.time", return_value=3*DAY):
                collect(snap)
            with patch("app.market_archive.time.time", return_value=4*DAY):
                collect(snap)
            data = report("AAPL")
            self.assertEqual(data["count"], 1)
            self.assertEqual(data["closes"], 1)
            self.assertEqual(data["recent"][0]["seen"], 3*DAY)
            self.assertEqual(data["listing"]["cik"], "320193")
            self.assertIsNone(report("XYZ"))

    def test_cutoffs(self):
        prices = [(i, 100+i, (i+1)*DAY) for i in range(12)]
        news = [dict(published=i*DAY, seen=20*DAY, model="FinBERT", score=.5) for i in range(10)]
        self.assertEqual(walk(prices,news,True)["samples"],0)
        folds = walk(prices,news)["folds"]
        self.assertEqual(folds[0]["train"],5)
        self.assertEqual(folds[0]["time"],7*DAY)
        prices[8] = (8, 90, 9*DAY)
        self.assertEqual(walk(prices,news)["folds"][0]["predicted"],folds[0]["predicted"])
        for row in news:
            row["seen"] = row["published"]+1
        self.assertEqual(len(walk(prices,news,True)["folds"]),len(folds))
        prices[2] = (2, 102, 20*DAY)
        self.assertEqual(walk(prices,news,True)["folds"][0]["time"],9*DAY)
