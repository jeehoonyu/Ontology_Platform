"""An ontology contract checks its referenced types in batches.

Validating a consumer's ontology contract read each referenced object type and action type with
its own query, and binding the contract then read each binding row with its own query before
writing it. Both now read in batches: the referenced types 500 ids a query, and the bindings
from the project's binding rows that bind already reads. Measured as the number of statements,
and checked against the issues and bindings worked out here.

Run from the repository root:  python oms/test_ontology_contract_bounds.py
"""
import hashlib
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'ontology_contract_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
os.environ.pop("ONTOLOGY_CONTRACT_ENFORCEMENT", None)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from app import models  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.ontology_runtime_v1 import OntologyResourceDefinition  # noqa: E402

client = TestClient(app)
CORPUS = 1_000
STATEMENT_CEILING = 30
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:800]}")
    return response.json() if response.content else {}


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


types = [f"type_{i:05d}" for i in range(CORPUS)]
actions = [f"action_{i:05d}" for i in range(CORPUS)]
# Two types where the column and the generator's record disagree. The contract check goes by
# the one rule every reader uses (semantic_scope.object_type_project, T11): the column, unless
# it was never set. So `claimed_elsewhere` (column unset, record "other") and `claimed_here`
# (column "other", record "default") are both another project's. Until 24 December this check
# let the record win, and called `claimed_here` this project's although authorization did not.
with SessionLocal() as db:
    db.execute(models.ObjectType.__table__.insert(), [
        {"id": type_id, "project_id": "default", "display_name": type_id, "description": None,
         "properties": {"name": {"type": "string"}}, "created_at": 1, "updated_at": 1}
        for type_id in types] + [
        {"id": "foreign_type", "project_id": "other", "display_name": "x", "description": None, "properties": {}, "created_at": 1, "updated_at": 1},
        {"id": "claimed_elsewhere", "project_id": "default", "display_name": "x", "description": None,
         "properties": {"__manager": {"project_id": "other"}}, "created_at": 1, "updated_at": 1},
        {"id": "claimed_here", "project_id": "other", "display_name": "x", "description": None,
         "properties": {"__manager": {"project_id": "default"}}, "created_at": 1, "updated_at": 1}])
    db.execute(models.ActionType.__table__.insert(), [
        {"id": action_id, "project_id": "default", "display_name": action_id, "description": None, "parameters": {}, "rules": {}}
        for action_id in actions] + [
        {"id": "foreign_action", "project_id": "other", "display_name": "x", "description": None, "parameters": {}, "rules": {}}])
    db.commit()


def request(version, payload, consumer="bulk_consumer"):
    return {"project_id": "default", "consumer_kind": "test", "consumer_id": consumer, "consumer_version": version, "payload": payload}


payload = {"widgets": [{"object_type_id": type_id, "properties": ["name"]} for type_id in types]
           + [{"action_type_id": action_id} for action_id in actions]}

# Validation of a large clean contract: no issue but the missing revision, which is a warning
# when enforcement is not strict.
with StatementCount() as counted:
    result = ok(client.post("/api/v1/ontology/contracts/validate", json=request("1", payload)), "validate bulk contract")
check(counted.count <= STATEMENT_CEILING, "validation statements stay bounded", counted.count)
validate_count = counted.count
check(result["status"] == "WARN", "bulk contract only warns", result["status"])
check([issue["code"] for issue in result["issues"]] == ["ACTIVE_ONTOLOGY_REVISION_REQUIRED"], "the only issue is the missing revision", result["issues"][:3])
check(len(result["references"]["object_types"]) == CORPUS and len(result["references"]["action_types"]) == CORPUS, "every reference is listed")

# Each kind of problem, in the order the references are listed.
mixed = {"widgets": [
    {"object_type_id": "type_00001"}, {"object_type_id": "missing_type"}, {"object_type_id": "foreign_type"},
    {"object_type_id": "claimed_elsewhere"}, {"object_type_id": "claimed_here"},
    {"action_type_id": "action_00001"}, {"action_type_id": "missing_action"}, {"action_type_id": "foreign_action"},
]}
result = ok(client.post("/api/v1/ontology/contracts/validate", json=request("1", mixed, "mixed")), "validate mixed contract")
codes = [(issue["code"], issue.get("object_type_id") or issue.get("action_type_id")) for issue in result["issues"]]
check(codes == [
    ("ACTIVE_ONTOLOGY_REVISION_REQUIRED", None),
    ("CROSS_PROJECT_OBJECT_TYPE", "claimed_elsewhere"),
    ("CROSS_PROJECT_OBJECT_TYPE", "claimed_here"),
    ("CROSS_PROJECT_OBJECT_TYPE", "foreign_type"),
    ("OBJECT_TYPE_NOT_FOUND", "missing_type"),
    ("CROSS_PROJECT_ACTION_TYPE", "foreign_action"),
    ("ACTION_TYPE_NOT_FOUND", "missing_action"),
], "each problem is found, in order", codes)
check(result["status"] == "FAIL", "a contract with errors fails", result["status"])
ok(client.post("/api/v1/ontology/contracts/bind", json=request("1", mixed, "mixed")), "binding a failing contract is refused", 422)


def bindings(consumer="bulk_consumer"):
    with SessionLocal() as db:
        return {
            row.resource_id: (row.status, row.version, (row.definition or {}).get("consumer_version"))
            for row in db.query(OntologyResourceDefinition).filter(OntologyResourceDefinition.resource_kind == "contract_binding")
            if (row.definition or {}).get("consumer_id") == consumer
        }


expected_v1 = {f"test:bulk_consumer:1:object_type:{type_id}" for type_id in types} | {f"test:bulk_consumer:1:action_type:{action_id}" for action_id in actions}

with StatementCount() as counted:
    bound = ok(client.post("/api/v1/ontology/contracts/bind", json=request("1", payload)), "bind bulk contract")
check(counted.count <= STATEMENT_CEILING, "first bind statements stay bounded", counted.count)
first_bind_count = counted.count
check(bound["binding_count"] == 2 * CORPUS, "every reference is bound", bound["binding_count"])
rows = bindings()
check(set(rows) == expected_v1, "one binding per reference", len(rows))
check(all(state == ("ACTIVE", 1, "1") for state in rows.values()), "new bindings are active at version 1")

# Binding the same version again finds the bindings it wrote and changes nothing.
with StatementCount() as counted:
    again = ok(client.post("/api/v1/ontology/contracts/bind", json=request("1", payload)), "bind the same version again")
check(counted.count <= STATEMENT_CEILING, "repeat bind statements stay bounded", counted.count)
check(again["binding_count"] == 2 * CORPUS, "the repeat bind covers every reference", again["binding_count"])
check(bindings() == rows, "a repeat bind leaves the bindings as they were")

# The same version with another contract is refused, because a published version is fixed.
smaller = {"widgets": [{"object_type_id": "type_00000", "properties": ["name"]}]}
ok(client.post("/api/v1/ontology/contracts/bind", json=request("1", smaller)), "changing a bound version is refused", 409)

# A new version binds its own references and archives the old version's. The runtime's clock
# counts whole seconds, so on a fast machine some old bindings were last written in the same
# second as the new bind and already hold its timestamp. Half of them are set to that second here
# and the clock is held there, so the archive meets rows whose timestamp changes beside rows
# whose timestamp stays, scattered through the table as they were in CI.
import app.ontology_runtime_v1 as runtime_v1  # noqa: E402
same_second = 5_000_000_000
with SessionLocal() as db:
    half = [row.id for row in db.query(OntologyResourceDefinition).filter(
        OntologyResourceDefinition.resource_kind == "contract_binding") if hashlib.sha256(row.id.encode()).digest()[0] % 2 == 0]
    db.query(OntologyResourceDefinition).filter(OntologyResourceDefinition.id.in_(half)).update(
        {"updated_at": same_second}, synchronize_session=False)
    db.commit()
check(0 < len(half) < 2 * CORPUS, "some old bindings share the new bind's second", len(half))
real_now = runtime_v1._now
runtime_v1._now = lambda: same_second
try:
    with StatementCount() as counted:
        ok(client.post("/api/v1/ontology/contracts/bind", json=request("2", smaller)), "bind a new version")
finally:
    runtime_v1._now = real_now
check(counted.count <= STATEMENT_CEILING, "new version bind statements stay bounded", counted.count)
rows = bindings()
check(rows["test:bulk_consumer:2:object_type:type_00000"] == ("ACTIVE", 1, "2"), "the new version's binding is active", rows.get("test:bulk_consumer:2:object_type:type_00000"))
check(all(rows[resource_id] == ("ARCHIVED", 2, "1") for resource_id in expected_v1), "the old version's bindings are archived")

print(f"ontology contract bounds: {passed} checks passed; validating {2 * CORPUS} references took {validate_count} statements, "
      f"binding them {first_bind_count} (ceiling {STATEMENT_CEILING}).")
tmpdir.cleanup()
