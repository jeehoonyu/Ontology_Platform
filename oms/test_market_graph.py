"""Offline filing, review authorization and historical reconstruction checks."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import market_graph as graph
from app.market_ops import exclusive
from app.production_auth import Principal, current_principal


class GraphTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = patch.dict(os.environ, MARKET_DB=str(Path(folder.name)/"archive.sqlite"))
        env.start()
        self.addCleanup(env.stop)
        self.user = Principal(id="test",display_name="Reviewer",email=None,roles=[],permissions=["view"])
        app = FastAPI()
        app.include_router(graph.router)
        app.dependency_overrides[current_principal] = lambda: self.user
        self.client = TestClient(app)
        with exclusive() as db:
            db.execute("INSERT INTO news VALUES ('DE',?,1,2,'John Deere rises','https://example.org',NULL,NULL,NULL)",
                       (graph.hashlib.sha256(b"john deere rises").hexdigest(),))
            graph.sync(db,["DE"])

    def read(self, symbol, **params):
        r = self.client.get("/financial/graph",params=dict(symbol=symbol,**params))
        self.assertEqual(r.status_code,200)
        return r.json()

    def decide(self, fact, status, evidence=None):
        return self.client.post("/financial/graph/review", json=dict(
            id=fact["id"], revision=fact["revision"], status=status, evidence=evidence,reason="Reviewed source",checked=True))

    def test_pilot_and_source_integrity(self):
        self.assertEqual(graph.candidates("AMD","AMD vs. Broadcom stock"),[])
        title="Apple to rival Meta"
        digest=graph.hashlib.sha256(title.lower().encode()).hexdigest()
        with exclusive() as db:
            db.execute("INSERT INTO news VALUES ('AAPL',?,1,2,?,'https://example.org/a',NULL,NULL,NULL)",(digest,title))
            graph.sync(db,["AAPL"])
            graph.sync(db,["AAPL"])
        items=[f for f in self.read("AAPL")["edges"] if f["kind"]=="competitor" and f["status"]=="pending"]
        self.assertEqual(len(items),1)
        fact=items[0]
        self.assertEqual(fact["check"],"archive match")
        self.assertTrue(fact["stale"])
        self.user.permissions.append("approve")
        request=dict(id=fact["id"],revision=1,status="approved")
        self.assertEqual(self.client.post("/financial/graph/review",json=request).status_code,422)
        with exclusive() as db,db:
            db.execute("UPDATE news SET title='altered' WHERE digest=?",(digest,))
        self.assertEqual(self.decide(fact,"approved").status_code,422)
        self.assertEqual(self.decide(fact,"rejected").status_code,200)
        self.assertFalse(self.read("AAPL",at=fact["changed"])["canReview"])

    def test_disclosure_reimport_keeps_history(self):
        self.user.permissions.append("approve")
        item=next(f for f in self.read("AAPL")["edges"] if f["kind"]=="disclosure")
        self.assertEqual(item["check"],"SEC catalog match")
        self.assertEqual(self.decide(item,"approved").status_code,200)
        with exclusive() as db:
            graph.sync(db,[])
        latest=next(f for f in self.read("AAPL")["edges"] if f["id"]==item["id"])
        self.assertEqual(latest["revision"],2)
        self.assertEqual(latest["history"][-1]["reason"],"Reviewed source")

    def test_listing_and_conflicts(self):
        for symbol, item in graph.DATA.items():
            data = self.read(symbol)
            self.assertEqual((data["verified"], data["pending"],data["conflicts"]),(10,90,0))
            self.assertEqual(graph.COMPANIES[symbol]["cik"],item["cik"])
            self.assertTrue(any(e["kind"]=="earnings" and e["url"]==item["release"] for e in data["edges"]))
        with exclusive() as db:
            db.execute("INSERT INTO listings VALUES ('AMD','AMD','wrong',NULL,NULL,NULL,NULL)")
            graph.sync(db,[])
        self.assertEqual(self.read("AMD")["conflicts"],1)

    def test_permission_replay_and_repeat_import(self):
        def story(**params):
            return next(f for f in self.read("DE",**params)["edges"] if f["kind"]=="mentions")
        fact=story()
        self.assertEqual(self.decide(fact,"approved").status_code,403)
        self.user.permissions.append("approve")
        approved=self.decide(fact,"approved").json()
        self.assertEqual(approved["revision"],2)
        self.assertEqual(self.decide(fact,"rejected").status_code,409)
        self.assertEqual(story(at=fact["changed"])["status"],"pending")
        self.assertEqual(self.decide(approved,"rejected").status_code,200)
        self.assertEqual(story(at=approved["changed"])["status"],"approved")
        with exclusive() as db:
            graph.sync(db,["DE"])
        self.assertEqual(story()["status"],"rejected")
        self.assertEqual(len(story()["history"]),3)
        self.assertFalse(self.read("DE",at=1)["edges"])

    def test_proposal_separate_from_peer(self):
        self.user.permissions.append("approve")
        peer=next(e for e in self.read("NVDA")["edges"] if e["kind"]=="peer")
        self.assertEqual(self.decide(peer,"propose","https://example.org").status_code,422)
        proposal=self.decide(peer,"propose",graph.DATA["NVDA"]["filing"]).json()
        self.assertEqual(proposal["status"],"pending")
        self.assertEqual(self.decide(proposal,"approved").status_code,403)
        self.user = Principal(id="second",display_name="Reviewer",email=None,roles=[],permissions=["view","approve"])
        self.assertEqual(self.decide(proposal,"approved").status_code,200)
        self.assertTrue(any(e["id"]==peer["id"] and e["status"]=="classified" for e in self.read("NVDA")["edges"]))


if __name__ == "__main__":
    unittest.main()
