import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.financial_market import router
from app.market_graph import sync
from app.market_ops import exclusive, DAY
from app.production_auth import Principal, current_principal


class WorkshopTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, MARKET_DB=str(Path(temp.name)/"test.db"))
        env.start()
        self.addCleanup(env.stop)
        app = FastAPI()
        app.include_router(router)
        self.viewer = Principal(id="viewer", display_name="Reader", email=None, roles=[], permissions=["view"])
        app.dependency_overrides[current_principal] = lambda: self.viewer
        self.client = TestClient(app)
        with exclusive() as db:
            sync(db, [])
            with db:
                db.executemany("INSERT INTO closes VALUES ('AAPL',?,?,?)",
                               [(i,100+i,400*DAY) for i in range(1,366)])
                db.executemany("INSERT INTO news VALUES ('AAPL',?,?,?,?,?,?,?,?)",
                               [(str(i),i*DAY,400*DAY,"News "+str(i),"https://example.org","Apple",.4,"FinBERT")
                                for i in range(1,366)])

    def test_window_pagination_and_observation(self):
        def read(timing, page=0):
            return self.client.get("/financial/workshop",params=dict(
                symbol="AAPL", days=365, timing=timing, page=page, end=365*DAY+1)).json()
        observed = read("seen")
        self.assertFalse(observed["prices"])
        self.assertFalse(observed["stories"])
        historical = read("published")
        self.assertEqual(len(historical["prices"]),365)
        self.assertEqual(len(historical["stories"]),10)
        self.assertEqual(historical["news"],365)
        self.assertEqual(read("published",1)["stories"][0]["title"],"News 355")
        self.assertEqual(len(historical["sentiment"]),365)
        self.assertTrue(historical["comparison"]["folds"])

    def test_bounds_and_permissions(self):
        path="/financial/workshop?symbol=AAPL"
        self.assertEqual(self.client.get(path+"&days=366").status_code,422)
        self.assertEqual(self.client.get(path+"&timing=invalid").status_code,422)
        self.viewer.permissions.clear()
        self.assertEqual(self.client.get(path).status_code,403)


if __name__ == "__main__":
    unittest.main()
