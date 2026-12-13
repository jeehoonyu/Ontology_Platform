"""An investigation's objects and their risk are read in batches.

Opening an investigation, drawing its graph or writing its report read each referenced object
on its own twice, then read it a third time to score it, with that object type's decision rules
and scorecards: five queries a reference, and an investigation may reference any number of
objects. The objects are now read 500 ids a query and the rules and scorecards once for each
object type. Measured as the number of statements, and checked against the objects and the
risk that scoring each reference on its own gives.

Run from the repository root:  python oms/test_investigation_refs_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'investigation_refs_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from app import decision_intelligence, investigations, models  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

PUMPS = 400
VALVES = 100
STATEMENT_CEILING = 40
passed = 0
client = TestClient(app)


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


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


def ok(response, label):
    check(response.status_code == 200, label, response.text[:300])
    return response.json()


with SessionLocal() as db:
    investigations._ensure_tables(db)
    decision_intelligence._ensure_tables(db) if hasattr(decision_intelligence, "_ensure_tables") else None
    db.execute(models.ObjectType.__table__.insert(), [
        {"id": type_id, "project_id": project, "display_name": type_id, "description": None, "properties": {},
         "created_at": 1, "updated_at": 1}
        for type_id, project in (("pump", "default"), ("valve", "default"), ("other_pump", "other"))])
    db.execute(models.ObjectInstance.__table__.insert(), [
        {"id": f"pump_{n:04d}", "project_id": "default", "object_type_id": "pump",
         "properties": {"name": f"Pump {n}", "pressure": n % 100, "status": "DOWN" if n % 7 == 0 else "UP"},
         "created_at": 1, "updated_at": 1}
        for n in range(PUMPS)] + [
        {"id": f"valve_{n:04d}", "project_id": "default", "object_type_id": "valve",
         "properties": {"title": f"Valve {n}", "leak": n % 3 == 0}, "created_at": 1, "updated_at": 1}
        for n in range(VALVES)] + [
        {"id": "foreign_pump", "project_id": "other", "object_type_id": "other_pump", "properties": {"name": "Foreign"},
         "created_at": 1, "updated_at": 1}])
    db.execute(decision_intelligence.DecisionRule.__table__.insert(), [
        {"id": "pump_pressure", "project_id": "default", "display_name": "High pressure", "description": None,
         "object_type_id": "pump", "expression": {"field": "pressure", "op": "gte", "value": 80}, "output_property": None,
         "severity": "high", "recommended_actions": ["inspect"], "active": True, "created_at": 1, "updated_at": 2},
        {"id": "pump_down", "project_id": "default", "display_name": "Down", "description": None,
         "object_type_id": "pump", "expression": {"field": "status", "op": "eq", "value": "DOWN"}, "output_property": None,
         "severity": "critical", "recommended_actions": ["dispatch"], "active": True, "created_at": 1, "updated_at": 1},
        {"id": "pump_inactive", "project_id": "default", "display_name": "Inactive", "description": None,
         "object_type_id": "pump", "expression": {}, "output_property": None,
         "severity": "critical", "recommended_actions": [], "active": False, "created_at": 1, "updated_at": 1},
    ])
    db.execute(decision_intelligence.DecisionScorecard.__table__.insert(), [
        {"id": "valve_card", "project_id": "default", "display_name": "Valve card", "description": None,
         "object_type_id": "valve", "features": [{"field": "leak", "op": "eq", "value": True, "weight": 90, "reason": "leaking"}],
         "thresholds": {"critical": 90}, "recommended_actions": ["replace"], "active": True, "created_at": 1, "updated_at": 1},
    ])
    refs = ([{"object_type_id": "pump", "object_id": f"pump_{n:04d}"} for n in range(PUMPS)]
            + [{"object_type_id": "valve", "object_id": f"valve_{n:04d}"} for n in range(VALVES)]
            + [{"object_type_id": "pump", "object_id": "missing_pump"},
               {"object_type_id": "valve", "object_id": "pump_0001_as_valve"},
               {"object_type_id": "valve", "object_id": "pump_0003"},
               {"object_type_id": "other_pump", "object_id": "foreign_pump"},
               {"object_type_id": "pump", "object_id": ""}])
    db.add(investigations.InvestigationWorkspace(
        id="inv_bounds", project_id="default", display_name="Bounds", description=None, status="OPEN", owner=None,
        object_refs=refs[:300], alert_ids=[], incident_ids=[], created_at=1, updated_at=1))
    db.add(investigations.EvidenceItem(
        id="ev_bounds", project_id="default", investigation_id="inv_bounds", title="Readings", source=None,
        object_refs=refs[250:], payload={}, tags=["field"], created_at=2))
    db.commit()


def expected_risk(ref):
    """What scoring one reference on its own answers: the old per-reference path."""
    with SessionLocal() as db:
        obj = db.get(models.ObjectInstance, ref.get("object_id")) if ref.get("object_id") else None
        if not obj or obj.project_id != "default":
            return None
        try:
            return decision_intelligence.score_object_by_id(db, str(ref.get("object_type_id")), str(ref.get("object_id")), project_id="default")
        except HTTPException:
            return None


distinct = list({f"{ref['object_type_id']}:{ref['object_id']}": ref for ref in refs}.values())
expected = {f"{ref['object_type_id']}:{ref['object_id']}": expected_risk(ref) for ref in distinct}
check(sum(1 for risk in expected.values() if risk) == PUMPS + VALVES, "every real reference scores")
check(expected["pump:pump_0098"]["band"] == "high" and expected["pump:pump_0007"]["score"] == 45,
      "the rules match", [expected["pump:pump_0098"], expected["pump:pump_0007"]])
check(expected["valve:valve_0003"]["score"] == 90 and expected["valve:valve_0001"]["score"] == 0, "the scorecard matches")
check(expected["valve:pump_0003"] is None and expected["other_pump:foreign_pump"] is None, "mismatched references have no risk")

with StatementCount() as counter:
    detail = ok(client.get("/investigations/inv_bounds"), "open the investigation")
check(counter.count <= STATEMENT_CEILING, f"opening {len(distinct)} references cost {counter.count} statements")
check(detail["risk"] == expected, "the investigation's risk is what scoring each reference gives")
check([obj["id"] for obj in detail["objects"]]
      == [f"pump_{n:04d}" for n in range(PUMPS)] + [f"valve_{n:04d}" for n in range(VALVES)] + ["pump_0003"],
      "the investigation's objects, in reference order", [obj["id"] for obj in detail["objects"]][-3:])
check(detail["objects"][0]["properties"]["name"] == "Pump 0" and "lineage" in detail["objects"][0], detail["objects"][0])

with StatementCount() as counter:
    graph = ok(client.get("/investigations/inv_bounds/graph"), "draw the graph")
check(counter.count <= STATEMENT_CEILING, f"the graph of {len(distinct)} references cost {counter.count} statements")
object_nodes = {node["id"]: node for node in graph["nodes"] if node["kind"] == "object"}
check(len(object_nodes) == PUMPS + VALVES, f"{len(object_nodes)} object nodes")
check(object_nodes["object:pump_0098"]["risk"] == expected["pump:pump_0098"], object_nodes["object:pump_0098"])
check(object_nodes["object:valve_0003"]["risk"] == expected["valve:valve_0003"] and object_nodes["object:valve_0003"]["label"] == "Valve 3",
      object_nodes["object:valve_0003"])
# `pump_0003` is referenced both as a pump and as a valve; the later reference draws the node, with no risk.
check(object_nodes["object:pump_0003"]["object_type_id"] == "pump" and object_nodes["object:pump_0003"]["risk"] is None,
      object_nodes["object:pump_0003"])
supports = [edge for edge in graph["edges"] if edge["kind"] == "supports"]
check(len(supports) == len([ref for ref in refs[250:] if f"object:{ref['object_id']}" in object_nodes]), f"{len(supports)} supports edges")

with StatementCount() as counter:
    report = client.post("/investigations/inv_bounds/report", json={})
check(report.status_code in (200, 201), "write the report", report.text[:300])
check(counter.count <= STATEMENT_CEILING, f"the report of {len(distinct)} references cost {counter.count} statements")
high = next(section for section in report.json()["sections"] if section["title"] == "High Risk Objects")["content"]
by_id = {}
for ref in distinct:
    by_id[ref.get("object_id")] = expected[f"{ref['object_type_id']}:{ref['object_id']}"]
want = [{"object_id": object_id, "band": risk.get("band"), "score": risk.get("score")}
        for object_id, risk in by_id.items() if risk and risk.get("band") in {"high", "critical"}]
check(high == want and len(want) > 0, f"{len(high)} high risk objects", high[:3])

print(f"investigation refs bounds: {passed} checks passed")
