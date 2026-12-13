"""A Pipeline Builder ontology output reads its existing objects in batches.

An ontology output node read each row's object with its own query, and writing each object read
its last change version, its last snapshot and, for a new object, the type's schema. The
existing objects are now read 500 ids a query, and the versions, snapshots and schema once for
the batch. Measured as the number of statements, and checked against the objects, change
events and snapshots worked out here.

Run from the repository root:  python oms/test_pipeline_ontology_output_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'pipeline_ontology_output_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from app import models  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.decision_intelligence import ObjectSnapshot  # noqa: E402
from app.main import app  # noqa: E402
from app.ontology_runtime_v1 import ObjectChangeEvent  # noqa: E402

client = TestClient(app)
CORPUS = 1_000
STATEMENT_CEILING = 150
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


def records(risk):
    rows = [{"asset_id": f"PA-{i:05d}", "asset_name": f"Pump {i}", "risk_score": risk + i / 10_000} for i in range(CORPUS)]
    rows.append({"asset_id": "PA-bad", "asset_name": None, "risk_score": 0.1})  # missing a required name
    rows.append({"asset_id": "held_elsewhere", "asset_name": "Other", "risk_score": 0.1})  # id of another type's object
    rows.append({"asset_id": "foreign_pump", "asset_name": "Foreign", "risk_score": 0.1})  # id of another project's object
    return rows


ok(client.post("/data-assets", json={"id": "pump_rows", "project_id": "default", "display_name": "Pump rows", "kind": "dataset",
                                     "asset_schema": {}, "records": records(0.2)}), "create input")
ok(client.post("/object-types", json={"id": "pump", "project_id": "default", "display_name": "Pump",
                                      "properties": {"assetId": {"type": "string"}, "name": {"type": "string"}, "riskScore": {"type": "number"}}}), "create pump type")
ok(client.put("/ontology/object-types/pump/profile", json={
    "api_name": "Pump", "primary_key": "assetId", "title_key": "name", "plural_name": "Pumps",
    "properties": {"assetId": {"base_type": "string", "required": True}, "name": {"base_type": "string", "required": True},
                   "riskScore": {"base_type": "double"}},
}), "profile pump type")
ok(client.post("/object-types", json={"id": "valve", "project_id": "default", "display_name": "Valve", "properties": {"name": {"type": "string"}}}), "create valve type")
ok(client.post("/objects", json={"id": "held_elsewhere", "object_type_id": "valve", "project_id": "default", "properties": {"name": "Valve"}}), "create valve object")
with SessionLocal() as db:
    db.execute(models.ObjectInstance.__table__.insert(), [
        {"id": "foreign_pump", "project_id": "elsewhere", "object_type_id": "pump", "properties": {"name": "Theirs"}, "created_at": 1, "updated_at": 1}])
    db.commit()
ok(client.post("/pipeline-builder/graphs", json={
    "id": "pump_graph", "project_id": "default", "display_name": "Pump graph", "nodes": [
        {"id": "input", "type": "input_dataset", "position": {"x": 0, "y": 0}, "config": {"asset_id": "pump_rows"}},
        {"id": "ontology", "type": "ontology_output", "position": {"x": 200, "y": 0}, "config": {
            "object_type_id": "pump", "primary_key": "asset_id",
            "property_mapping": {"asset_id": "assetId", "asset_name": "name", "risk_score": "riskScore"},
            "write_mode": "upsert", "on_error": "quarantine", "quarantine_asset_id": "pump_quarantine", "source_asset_id": "pump_rows",
        }},
    ], "edges": [{"source": "input", "target": "ontology"}], "parameters": {}, "status": "DRAFT",
}), "create graph", 201)


def state():
    with SessionLocal() as db:
        objects = {row.id: (row.object_type_id, dict(row.properties or {})) for row in db.query(models.ObjectInstance)}
        versions = {}
        for row in db.query(ObjectChangeEvent).filter(ObjectChangeEvent.object_type_id == "pump"):
            versions.setdefault(row.object_id, []).append(row.object_version)
        seqs = {}
        for row in db.query(ObjectSnapshot).filter(ObjectSnapshot.object_type_id == "pump"):
            seqs.setdefault(row.object_id, []).append(row.seq)
        return objects, versions, seqs


ids = [f"PA-{i:05d}" for i in range(CORPUS)]

with StatementCount() as counted:
    preview = ok(client.post("/pipeline-builder/graphs/pump_graph/preview", json={"limit": CORPUS + 10}), "preview")
preview_count = counted.count
contract = preview["ontology_contracts"][0]
check(contract["accepted_rows"] == CORPUS and contract["rejected_rows"] == 3 and contract["created_objects"] == CORPUS, "preview counts every row", contract)
codes = {violation["object_id"]: [error["code"] for error in violation["errors"]] for violation in contract["violations"]}
check(codes == {"PA-bad": ["REQUIRED_PROPERTY_MISSING"], "held_elsewhere": ["OBJECT_ID_CONFLICT"], "foreign_pump": ["OBJECT_ID_CONFLICT"]},
      "preview rejects the bad row and both conflicting ids", codes)

with StatementCount() as counted:
    delivered = ok(client.post("/pipeline-builder/graphs/pump_graph/deliver", json={"actor": "test"}), "first delivery")
create_count = counted.count
check(delivered["metrics"]["materialized_objects"] == CORPUS, "first delivery writes every accepted row", delivered["metrics"])
objects, versions, seqs = state()
check(all(objects[object_id] == ("pump", {"assetId": object_id, "name": f"Pump {i}", "riskScore": 0.2 + i / 10_000})
          for i, object_id in enumerate(ids)), "every pump is created with its properties")
check(objects["held_elsewhere"] == ("valve", {"name": "Valve"}), "the other type's object is left alone")
check(objects["foreign_pump"] == ("pump", {"name": "Theirs"}), "the other project's object is left alone")
check("PA-bad" not in objects, "the rejected row writes no object")
check(all(versions.get(object_id) == [1] for object_id in ids), "each new pump has change version 1",
      [versions.get(object_id) for object_id in ids[:3]])

# Change every risk and deliver again: each pump is updated, with its next version and snapshot.
with SessionLocal() as db:
    db.get(models.DataAsset, "pump_rows").records = records(0.5)
    db.commit()
with StatementCount() as counted:
    delivered = ok(client.post("/pipeline-builder/graphs/pump_graph/deliver", json={"actor": "test"}), "second delivery")
update_count = counted.count
objects, versions, seqs_after = state()
check(all(objects[object_id][1]["riskScore"] == 0.5 + i / 10_000 for i, object_id in enumerate(ids)), "every pump takes its new risk")
check(all(sorted(versions[object_id]) == [1, 2] for object_id in ids), "each updated pump has change versions 1 and 2",
      [versions.get(object_id) for object_id in ids[:3]])
check(all(len(seqs_after[object_id]) == len(seqs.get(object_id, [])) + 1 for object_id in ids), "each updated pump gains one snapshot")
check(all(max(seqs_after[object_id]) == max(seqs.get(object_id, [0])) + 1 for object_id in ids), "each new snapshot takes the next seq")

# Delivering the same rows again changes nothing.
with StatementCount() as counted:
    ok(client.post("/pipeline-builder/graphs/pump_graph/deliver", json={"actor": "test"}), "repeat delivery")
unchanged_count = counted.count
objects_again, versions_again, seqs_again = state()
check((objects_again, versions_again, seqs_again) == (objects, versions, seqs_after), "a repeat delivery writes nothing new")

# Each updated pump still closes its prior change interval with one UPDATE of its own: that is
# the object write path's recorded cost (docs/object-write-cost-evidence.json), not a read.
check(preview_count <= STATEMENT_CEILING, "preview statements stay bounded", preview_count)
check(create_count <= STATEMENT_CEILING, "first delivery statements stay bounded", create_count)
check(update_count <= CORPUS + STATEMENT_CEILING, "second delivery adds only the interval close per pump", update_count)
check(unchanged_count <= STATEMENT_CEILING, "repeat delivery statements stay bounded", unchanged_count)

print(f"pipeline ontology output bounds: {passed} checks passed; {CORPUS} rows: preview {preview_count} statements, "
      f"first delivery {create_count}, second {update_count}, repeat {unchanged_count}.")
tmpdir.cleanup()
