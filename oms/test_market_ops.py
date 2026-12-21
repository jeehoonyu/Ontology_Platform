"""Offline regression checks for scheduled and operator recovery."""
import asyncio
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, patch

import collect_markets
from app import market_ops as ops
from app.market_backup import restore

DAY = ops.DAY
TODAY = (date(2026, 12, 15)-ops.EPOCH).days
NOW = TODAY*DAY+84660
GOOD = dict(symbol="NVDA", quote=dict(points=[((TODAY-i)*DAY,100-i) for i in range(1,5)]),
            stories=[dict(published=NOW-10, title="Nvidia gains", url="https://example.org",
                          company_score=.5, company_method="FinBERT")], archive=[])


class Operations(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for context in (patch.dict(os.environ, MARKET_DB=str(self.root/"archive.db"), FINBERT_DIR=folder.name),
                        patch("time.time", return_value=NOW)):
            context.start()
            self.addCleanup(context.stop)

    def run_feeds(self, feeds, kind="scheduled"):
        with patch.object(collect_markets, "market", AsyncMock(side_effect=feeds)):
            return asyncio.run(collect_markets.main(["NVDA"], kind, delay=0))

    def test_scheduled_training_and_backup(self):
        with patch.dict(os.environ, MARKET_TRAIN="1"), patch("train_forecasts.run") as train:
            for _ in range(2):
                self.assertEqual(self.run_feeds([GOOD]), 0)
            self.assertEqual(train.call_count, 2)
        runs = ops.health()["runs"]
        self.assertEqual([r["id"] for r in runs], [2, 1])
        for row in runs:
            self.assertEqual((row["state"], row["stage"]), ("complete", "finished"))
            snapshot = self.root/"archive.db.backups"/row["backup"]
            self.assertEqual(restore(snapshot,self.root/row["backup"])["closes"], 4)

    def test_training_and_disk_failure(self):
        with self.assertLogs(level="ERROR"), patch.dict(os.environ, MARKET_TRAIN="1"), \
                patch("train_forecasts.run", side_effect=ValueError):
            self.assertEqual(self.run_feeds([GOOD]), 1)
        run = ops.health()["runs"][0]
        self.assertEqual(run["error"], "training: ValueError")
        self.assertTrue(run["backup"])
        with self.assertLogs(level="ERROR"), patch.object(collect_markets,"backup",side_effect=OSError):
            self.assertEqual(self.run_feeds([GOOD]), 1)
        run = ops.health()["runs"][0]
        self.assertEqual((run["state"],run["error"],run["backup"]),("failed","backup: OSError",None))
        self.assertIsNone(ops.health()["last"])

    def test_abandoned_stages(self):
        for target in ("collection","freeze","graph","summary","training","backup"):
            with ops.exclusive() as db:
                run = ops.start(db,["NVDA"],"scheduled")
                with db:
                    db.execute("INSERT INTO run_progress VALUES (?,?,?)",(run,target,NOW-901))
                self.assertTrue(ops.health()["runs"][0]["stalled"])
            self.assertEqual(self.run_feeds([GOOD]),0)
            rows = ops.health()["runs"]
            self.assertEqual((rows[1]["state"],rows[1]["stage"]),("interrupted",target))
        with ops.exclusive() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM closes").fetchone()[0],4)
            self.assertEqual(db.execute("SELECT count(*) FROM news").fetchone()[0],1)

    def test_retry_and_restore(self):
        self.assertEqual(self.run_feeds([dict(GOOD, archive=None), GOOD]), 0)
        status = ops.health()
        self.assertFalse(status["missed"])
        run = status["runs"][0]
        self.assertEqual((run["retries"], run["duplicates"], run["news"]), (1,5,1))
        dest = self.root/"restore.db"
        source = self.root/"archive.db.backups"/run["backup"]
        self.assertEqual(restore(source,dest)["closes"],4)
        with self.assertRaises(FileExistsError):
            restore(source,dest)
        source.write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            restore(source,self.root/"bad.db")

    def test_failure_keeps_last_success(self):
        self.run_feeds([GOOD])
        with self.assertLogs(level="ERROR"):
            self.assertEqual(self.run_feeds([TimeoutError(), TimeoutError()]),1)
        self.assertEqual(ops.health()["last"],NOW)
        self.assertIn("Yahoo prices", ops.health()["failures"][0]["issues"])
        self.assertEqual(self.run_feeds([GOOD],"retry"),0)
        self.assertFalse(ops.health()["failures"])
        with self.assertRaises(ValueError):
            self.run_feeds([GOOD],"retry")
        with patch("time.time",return_value=NOW+DAY):
            self.assertTrue(ops.health()["missed"])
            self.assertEqual(ops.health()["failures"][0]["issues"], "stale close")

    def test_overlap_restart_and_holiday(self):
        with ops.exclusive() as db:
            ops.start(db,["NVDA"],"manual")
            with self.assertRaises(ops.Busy):
                with ops.exclusive():
                    self.fail("second writer acquired")
        with ops.exclusive():
            self.assertEqual(ops.health()["runs"][0]["state"], "interrupted")
        self.assertEqual(ops.session(TODAY+12),TODAY+9)

    def test_lagging_feed_does_not_erase_stored_close(self):
        self.run_feeds([GOOD])
        late = dict(GOOD, quote=dict(points=GOOD["quote"]["points"][1:]))
        self.assertEqual(self.run_feeds([late]), 0)
        status = ops.health()
        self.assertEqual(status["lagging"], ["NVDA"])
        self.assertFalse(status["failures"])
        with ops.exclusive() as db:
            self.assertEqual(db.execute("SELECT seen FROM news").fetchone()[0], NOW)

    def test_frozen_predictions(self):
        self.run_feeds([GOOD])
        with ops.exclusive() as db:
            ops.freeze(db,"NVDA","v1")
            ops.freeze(db,"NVDA","v2")
            self.assertEqual(db.execute("SELECT model FROM forecasts").fetchone()[0],"v1")
            for i in (1,2):
                db.execute("INSERT INTO closes VALUES (?,?,?,?)",("NVDA",TODAY+i,100+i,NOW+3*DAY))
            with patch("time.time",return_value=NOW+3*DAY):
                ops.freeze(db,"NVDA","v2")
            self.assertEqual(ops.health()["settled"],1)
            self.assertEqual(ops.health()["forecasts"],1)


if __name__ == "__main__":
    unittest.main()
