"""Two decisions on what ontology health reports (PLAN_MIDTERM D4 and D9, 24 December).

D4: a required property's empty string is a value, as writes, SHACL `sh:minCount` and JSON
Schema `required` take it; only a missing or null value is REQUIRED_VALUE_MISSING.
D9: the score is the share of the model that is sound, weighted by severity, not 100 less 12
an error and 4 a warning, which made any model with 25 warnings 0 whatever its size.

  python oms/test_health_decisions.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'health_decisions.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app import ontology_health  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label):
    assert response.status_code == 200, f"{label}: {response.status_code} {response.text[:800]}"
    return response.json()


ok(client.post("/object-types", json={"id": "note_card", "project_id": "default", "display_name": "Note card",
                                       "description": "A card with a required title",
                                       "properties": {"cardId": {"type": "string"}, "title": {"type": "string"}}}), "type")
ok(client.put("/ontology/object-types/note_card/profile", json={
    "api_name": "NoteCard", "primary_key": "cardId", "title_key": "title", "plural_name": "Note cards",
    "properties": {"cardId": {"base_type": "string", "required": True}, "title": {"base_type": "string", "required": True}}}), "profile")
ok(client.post("/objects", json={"id": "card_blank", "project_id": "default", "object_type_id": "note_card",
                                  "properties": {"cardId": "C-1", "title": ""}}), "a blank title is written")
run = ok(client.post("/ontology/health/run", json={"project_id": "default", "object_type_id": "note_card"}), "run")
check(not any(item["code"] == "REQUIRED_VALUE_MISSING" for item in run["findings"]), "D4: an empty string is a value", run["findings"])
# Writes refuse a missing title, so a row stored before the rule stands in for one.
from app import models  # noqa: E402
from app.database import SessionLocal  # noqa: E402
with SessionLocal() as db:
    db.execute(models.ObjectInstance.__table__.insert(), [{
        "id": "card_none", "project_id": "default", "object_type_id": "note_card", "properties": {"cardId": "C-2"},
        "source_asset_id": None, "materialization_id": None, "is_active": True, "retired_at": None, "lineage": {},
        "created_at": 2_000_000_000, "updated_at": 2_000_000_000}])
    db.commit()
run = ok(client.post("/ontology/health/run", json={"project_id": "default", "object_type_id": "note_card"}), "run again")
missing = [item for item in run["findings"] if item["code"] == "REQUIRED_VALUE_MISSING"]
check(len(missing) == 1 and missing[0]["count"] == 1, "a null still is missing, and only it", missing)

# D9, on the scoring itself.
subjects = {("object_type", f"t{index}") for index in range(100)}
warnings = [{"severity": "WARN", "resource_type": "object_type", "resource_id": f"t{index}"} for index in range(25)]
check(ontology_health.health_score(warnings, {}, subjects) == 94, "25 warnings over 100 types cost a quarter share each",
      ontology_health.health_score(warnings, {}, subjects))
check(ontology_health.health_score(warnings * 3, {}, subjects) == 94, "a type's further warnings cost nothing more")
error = [{"severity": "ERROR", "resource_type": "object_type", "resource_id": "t0", "object_type_id": "t0"}]
check(ontology_health.health_score(error + warnings, {}, subjects) == 93, "an error costs its type's whole share, not a quarter more",
      ontology_health.health_score(error + warnings, {}, subjects))
orphan = [{"severity": "ERROR", "resource_type": "link_instance", "resource_id": "x"}]
check(ontology_health.health_score(orphan, {}, subjects) == 99, "a project-wide error counts as one more subject",
      ontology_health.health_score(orphan, {}, subjects))
check(ontology_health.health_score([{"severity": "WARN", "resource_type": "object_type", "resource_id": "t1"}], {},
                                   {("object_type", f"t{index}") for index in range(1000)}) == 99,
      "a flagged model never reads 100")
check(ontology_health.health_score([{"severity": "INFO", "resource_type": "object_type", "resource_id": "t1"}], {}, subjects) == 100,
      "information costs nothing")
check(ontology_health.health_score(warnings, {}, set()) == 0, "with no types the old scale stands")
check(run["score"] < 100 and run["status"] == "FAIL", "the route scores by the share", run["score"])

print(f"test_health_decisions: {passed} checks passed")
