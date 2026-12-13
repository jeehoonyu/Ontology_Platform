"""A hypothesis checks its linked evidence in batches.

Adding a hypothesis to an investigation, or changing its linked evidence, checked each linked
evidence id with its own read. It now reads the investigation's evidence among the ids in
batches of 500 and still refuses the first id, in the order given, that is not evidence of
this investigation. Measured as the number of statements, and checked against the ids
worked out here.

Run from the repository root:  python oms/test_hypothesis_evidence_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'hypothesis_evidence_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models  # noqa: E402,F401
from app.investigations import EvidenceItem, InvestigationHypothesis  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
CEILING = 3_100
STATEMENT_CEILING = 30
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


ok(client.post("/investigations", json={"id": "case", "display_name": "Case", "object_refs": []}), "investigation")
ok(client.post("/investigations", json={"id": "other_case", "display_name": "Other", "object_refs": []}), "other investigation")
with SessionLocal() as db:
    db.execute(EvidenceItem.__table__.insert(), [
        {"id": f"ev_{i:05d}", "project_id": "default", "investigation_id": "case", "title": f"E{i}", "source": None,
         "object_refs": [], "payload": {}, "tags": [], "created_at": 1} for i in range(CORPUS)] + [
        {"id": "foreign", "project_id": "default", "investigation_id": "other_case", "title": "F", "source": None,
         "object_refs": [], "payload": {}, "tags": [], "created_at": 1}])
    db.commit()

linked = [f"ev_{i:05d}" for i in range(CORPUS)]
with StatementCount() as statements:
    made = ok(client.post("/investigations/case/hypotheses", json={"id": "h1", "statement": "S", "linked_evidence_ids": linked}),
              "hypothesis with every piece of evidence")
check(statements.count <= STATEMENT_CEILING, "statements to add a hypothesis", statements.count)
check(made["linked_evidence_ids"] == linked, "linked evidence kept in order")

# The first id that is not this investigation's evidence is the one refused, in the order given.
bad = linked[:1000] + ["foreign"] + linked[1000:2000] + ["missing"]
refused = ok(client.post("/investigations/case/hypotheses", json={"id": "h2", "statement": "S", "linked_evidence_ids": bad}),
             "hypothesis with foreign evidence", 422)
check("'foreign'" in refused["detail"], "foreign evidence named first", refused)
refused = ok(client.post("/investigations/case/hypotheses", json={"id": "h2", "statement": "S", "linked_evidence_ids": ["missing", "foreign"]}),
             "hypothesis with missing evidence", 422)
check("'missing'" in refused["detail"], "missing evidence named first", refused)
with SessionLocal() as db:
    check(db.get(InvestigationHypothesis, "h2") is None, "refused hypothesis not saved")

with StatementCount() as statements:
    patched = ok(client.patch("/investigations/case/hypotheses/h1", json={"linked_evidence_ids": linked[::-1]}),
                 "change linked evidence")
check(statements.count <= STATEMENT_CEILING, "statements to change linked evidence", statements.count)
check(patched["linked_evidence_ids"] == linked[::-1], "changed evidence kept in order")
refused = ok(client.patch("/investigations/case/hypotheses/h1", json={"linked_evidence_ids": linked[:5] + ["foreign"]}),
             "change to foreign evidence", 422)
check("'foreign'" in refused["detail"], "patch names foreign evidence", refused)
with SessionLocal() as db:
    check(db.get(InvestigationHypothesis, "h1").linked_evidence_ids == linked[::-1], "refused change left the evidence")
ok(client.patch("/investigations/case/hypotheses/h1", json={"statement": "Only the statement"}), "patch without evidence")

print(f"HYPOTHESIS EVIDENCE BOUNDS verified: {passed} checks, {statements.count} statements to link {CORPUS} items.")
