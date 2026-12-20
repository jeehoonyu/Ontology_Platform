import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from app.financial_market import research, position
from historical_dataset import store, encode
from relative_study import excess, regime
from research_recovery import recover, snapshot, readiness


class ResearchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.db = self.folder/"market.sqlite"
        env = patch.dict(os.environ, MARKET_DB=str(self.db))
        env.start()
        self.addCleanup(env.stop)

    def test_leave_one_out_and_market(self):
        values = {"a":.2,"b":.3,"c":.5}
        result = excess(values,.1,[list(values)],"Sector relative")
        self.assertAlmostEqual(result["a"],-.2)
        self.assertAlmostEqual(excess(values,.1,[],"Market relative")["c"],.4)

    def test_future_price_cannot_change_regime(self):
        bars = {i:100+i for i in range(30)}
        original = regime(bars,list(bars),25)
        bars[24] = bars[25] = 1
        self.assertEqual(regime(bars,list(bars),25),original)

    def test_pinned_report_and_ledger(self):
        ledger = store(encode([dict(day=40,cutoff=38,trainEnd=30,model="m",state="low",
                                    scores={"A":[.3]},weights={"A":{"A":.05}})]))
        version = store(encode(dict(results={"1":{"Absolute":{"ledger":ledger}}},vectors="inputs",
                                    code="test",source="data",first=1,last=2)))
        self.assertEqual(research(version)["version"],version)
        self.assertEqual(position("A",version,"Absolute",1)["weights"]["A"],.05)
        with self.assertRaises(HTTPException):
            research(ledger)
        with self.assertRaises(HTTPException):
            position("A",version,"Absolute",1,2)
        (self.folder/"research-v1"/"objects"/ledger).write_bytes(b"[]")
        with self.assertRaises(HTTPException):
            position("A",version,"Absolute",1)

    def test_recovery_and_review_volume(self):
        db = sqlite3.connect(self.db)
        db.execute("CREATE TABLE phase4_results(day,horizon)")
        db.executemany("INSERT INTO phase4_results VALUES (?,1)",[(1,)]*1000)
        db.commit()
        db.close()
        self.db.with_suffix(".relative.json").write_bytes(b"{}")
        backup = self.folder/"copy"
        snapshot(self.db,backup)
        copy = recover(backup,self.folder/"restored")
        self.assertFalse(list(readiness(copy))[0]["volume_met"])
        with self.assertRaises(FileExistsError):
            recover(backup,self.folder/"restored")
        (backup/"market.relative.json").write_bytes(b"bad")
        with self.assertRaises(ValueError):
            recover(backup,self.folder/"second")
