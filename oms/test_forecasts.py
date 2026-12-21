import unittest
import sqlite3
import tempfile
import json
from pathlib import Path
from unittest.mock import patch
import train_forecasts as f


class ForecastTest(unittest.TestCase):
    def test_cost_and_overlapping_positions(self):
        rows=[dict(s="AAPL",day=i,exit=i+5,r=.1,p=[1]) for i in (1,2,6)]
        rows.append(dict(s="B",day=1,exit=6,r=-.1,p=[0]))
        m=f.metrics(rows,0)
        self.assertEqual((m["trades"],m["opportunities"]),(2,3))
        self.assertAlmostEqual(m["net10"],(.2-.0042)/3)
        self.assertAlmostEqual(m["balanced"],1)

    def test_horizon_purge(self):
        for h in f.HORIZONS:
            rows={d:[dict(day=d,exit=d+h,x=[0,0,0,1,1],r=(-1)**i) for i in range(10)] for d in range(40)}
            def check(train,today):
                self.assertLess(max(r["exit"] for r in train),today[0]["day"])
                for row in today:
                    row["p"]=[0,1]
            with patch.object(f,"fit",side_effect=lambda train:train),patch.object(f,"predict",side_effect=check):
                tests,_,_=f.evaluate(rows,range(40),h)
                self.assertEqual(tests[0]["day"],5+h)

    def test_features_exclude_recent_prices_and_gaps(self):
        prices={i:i+1 for i in range(10)}
        x=f.features(prices,list(range(10)),8,[1,-.2])
        prices[7]=prices[8]=999
        self.assertEqual(f.features(prices,list(range(10)),8,[1,-.2]),x)
        del prices[4]
        self.assertIsNone(f.features(prices,list(range(10)),8,[1,-.2]))

    def test_immutable_forecast_and_settlement(self):
        with tempfile.TemporaryDirectory() as folder, sqlite3.connect(":memory:") as db:
            db.executescript(f.SCHEMA)
            row=dict(s="AAPL",day=100,x=[.1,.2,.3,.4,.5],p=[1]*6)
            with patch.object(f,"path",return_value=Path(folder)/"lab.db"), patch.object(
                    f,"fit",return_value=({},None,None)), patch.object(f,"predict"), patch(
                    "time.time",return_value=100*f.DAY):
                for h in f.HORIZONS:
                    def save(n):
                        return f.persist(db,{"AAPL":dict(enumerate(range(1,n+1),100))},
                                         list(range(100,100+n)),h,[dict(day=1)],[row],99*f.DAY)
                    row["p"]=[1]*6
                    self.assertEqual(save(0)["recorded"],1)
                    row["p"]=[0]*6
                    self.assertEqual(save(h)["observed"]["n"],0)
                    self.assertEqual(save(h+1)["observed"]["models"]["LightGBM"]["accuracy"],1)
                    self.assertEqual(save(h+1)["recorded"],1)

    def test_split_reconciliation(self):
        with tempfile.TemporaryDirectory() as folder, sqlite3.connect(":memory:") as db:
            from app.market_archive import SCHEMA
            db.executescript(SCHEMA)
            db.executemany("INSERT INTO closes VALUES ('AAPL',?,?,1)",[(1,100),(2,50),(3,51)])
            lab=Path(folder)/"lab.sqlite"
            lab.with_suffix(".actions.json").write_text(json.dumps({"AAPL":[{"1":50,"2":50},
                {"split":{"date":3*f.DAY,"numerator":2,"denominator":1}}]}))
            with patch.object(f,"path",return_value=lab):
                self.assertEqual(f.prices_and_news(db,4*f.DAY)[0]["AAPL"],{1:50,2:50,3:51})

    def test_interval_and_calibration(self):
        rows=[dict(s="AAPL",day=i,exit=i+1,r=1,p=[0,0,0,0,.9]) for i in range(12)]
        self.assertEqual(f.interval(rows,4,0,1),[1,1])
        self.assertIsNone(f.interval(rows,4,0,20))
        self.assertAlmostEqual(f.metrics(rows,4)["brier"],.01)


if __name__=="__main__":
    unittest.main()
