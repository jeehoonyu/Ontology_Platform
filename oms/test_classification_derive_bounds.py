"""Deriving a data classification reads its upstreams in batches.

`POST /classification/compute-data` derives the strictest classification from a list of
upstream classifications. It read each upstream with its own query. It now reads them in
batches of 500 and still checks each id in the order given, so the first missing or foreign
one is the one refused. Measured as the number of statements, and checked against the level
and categories worked out here.

Run from the repository root:  python oms/test_classification_derive_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'classification_derive_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models  # noqa: E402,F401
from app.classification_ops import ClsClassification  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
CEILING = 3_100
STATEMENT_CEILING = 15
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


class IdentityMapWatch:
    def __init__(self):
        self.peak = 0

    def __enter__(self):
        self._listener = lambda session, instance: self._sample(session)
        event.listen(Session, "loaded_as_persistent", self._listener)
        return self

    def _sample(self, session):
        self.peak = max(self.peak, len(session.identity_map))

    def __exit__(self, *exc):
        event.remove(Session, "loaded_as_persistent", self._listener)
        return False


class StatementCount:
    def __init__(self):
        self.count = 0

    def __enter__(self):
        self._listener = lambda *args: setattr(self, "count", self.count + 1)
        event.listen(engine, "before_cursor_execute", self._listener)
        return self

    def __exit__(self, *exc):
        event.remove(engine, "before_cursor_execute", self._listener)
        return False




def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:300]}")
    return response.json() if response.content else {}


LEVELS = ["unclassified", "confidential", "secret", "top_secret"]
for scheme_id in ("us", "uk"):
    ok(client.post("/classification/schemes", json={"id": scheme_id, "display_name": scheme_id, "levels": LEVELS,
                                                    "category_groups": [["NOFORN"], ["REL_A", "REL_B"]]}),
       f"scheme {scheme_id}", 201)
rows = []
for i in range(CORPUS):
    rows.append({"id": f"cls_{i:05d}", "scheme_id": "us", "kind": "data", "level": LEVELS[min(i % 7, 2)],
                 "categories": [f"cat_{i % 11}"] if i % 3 else [], "derived": False, "created_at": 1})
rows.append({"id": "top", "scheme_id": "us", "kind": "data", "level": "top_secret", "categories": ["NOFORN"],
             "derived": False, "created_at": 1})
rows.append({"id": "british", "scheme_id": "uk", "kind": "data", "level": "secret", "categories": [], "derived": False,
             "created_at": 1})
with SessionLocal() as db:
    db.execute(ClsClassification.__table__.insert(), rows)
    db.commit()
by_id = {row["id"]: row for row in rows}


def expected(ids):
    picked = [by_id[i] for i in ids]
    level = LEVELS[max(LEVELS.index(row["level"]) for row in picked)]
    return level, sorted(set().union(*[set(row["categories"]) for row in picked]))


ids = [f"cls_{i:05d}" for i in range(CORPUS)]
for label, upstream in (("every upstream", ids), ("with the top one", ids[:1500] + ["top"] + ids[1500:]),
                        ("repeats", ids[:10] * 3)):
    with StatementCount() as statements:
        derived = ok(client.post("/classification/compute-data", json={"scheme_id": "us", "upstream_classification_ids": upstream}),
                     f"derive {label}", 201)
    check(statements.count <= STATEMENT_CEILING, f"statements to derive {label}", statements.count)
    check((derived["level"], derived["categories"]) == expected(upstream), f"derived {label}", derived)
    check(derived["derived"] is True, f"derived flag {label}")

# The first id refused is the first bad one in the order given, whichever way it is bad.
refused = ok(client.post("/classification/compute-data", json={"scheme_id": "us", "upstream_classification_ids": ids[:5] + ["british", "missing"]}),
             "foreign scheme first", 422)
check("'british'" in refused["detail"], "foreign scheme named", refused)
refused = ok(client.post("/classification/compute-data", json={"scheme_id": "us", "upstream_classification_ids": ids[:5] + ["missing", "british"]}),
             "missing first", 404)
check("'missing'" in refused["detail"], "missing named", refused)

with StatementCount() as statements:
    kept = ok(client.post("/classification/compute-data", json={"scheme_id": "us", "upstream_classification_ids": ids, "persist": True,
                                                                "id": "kept"}), "derive and keep", 201)
check(statements.count <= STATEMENT_CEILING, "statements to derive and keep", statements.count)
with SessionLocal() as db:
    row = db.get(ClsClassification, "kept")
    check(row is not None and (row.level, row.categories) == expected(ids), "kept row")

print(f"CLASSIFICATION DERIVE BOUNDS verified: {passed} checks, {statements.count} statements for {CORPUS} upstreams.")
