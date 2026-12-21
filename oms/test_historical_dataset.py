import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from app.financial_market import history_quality
from historical_dataset import as_of, encode, load, root, sha, store, utc

EPS = dict(id="NVDA",kind="eps",period="2024Q1",value=2.5,estimate=2,basis="GAAP",
           consensus="2024-04-01T15:00:00Z",released="2024-04-01T16:00:00Z",
           observed="2024-04-01T17:00:00Z",source="fixture")
NOW = utc("2024-04-01T18:00:00Z")


class HistoricalTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name)/"history.sqlite"
        env = patch.dict(os.environ,MARKET_DB=str(self.file))
        env.start()
        self.addCleanup(env.stop)

    def test_late_revision_does_not_change_past(self):
        for kind in ("macro","eps"):
            first = dict(EPS,kind=kind)
            later = dict(first,value=100,observed="2024-04-02T18:00:00Z",corrected="2024-04-02T17:00:00Z")
            self.assertEqual(as_of([later,first],NOW)[0],[first])
            self.assertEqual(as_of([later,first],NOW+86400)[0],[later])
            self.assertEqual(as_of([first],NOW-3601)[0],[])

    def test_quarantine(self):
        bad = [dict(EPS,consensus=EPS["released"]),dict(EPS,observed="2024-04-01"),
               dict(EPS,source=""),dict(EPS,basis=""),dict(EPS,estimate=None)]
        valid,excluded = as_of(bad,NOW)
        self.assertFalse(valid)
        self.assertEqual(len(excluded),len(bad))

    def test_input_hash(self):
        key = store(encode(EPS))
        self.assertEqual(load(key),EPS)
        (root()/"objects"/key).write_bytes(b"{}")
        with self.assertRaises(ValueError):
            load(key)

    def test_verified_report(self):
        self.assertIsNone(history_quality()["report"])
        file = self.file.with_suffix(".quality.json")
        report = {"studies":{"20":1,"5":2}}
        file.write_bytes(encode(dict(report,reportHash=sha(encode(report)))))
        self.assertEqual(history_quality()["report"],report)
        file.write_text(json.dumps(dict(report,reportHash="bad")))
        with self.assertRaises(HTTPException):
            history_quality()
