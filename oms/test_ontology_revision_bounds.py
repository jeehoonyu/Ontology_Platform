"""Capturing and rolling back an ontology revision read their resources in batches.

`POST /ontology/revisions/capture` read each object type's profile with its own query, and
`POST /ontology/environments/{name}/rollback` (like publishing a change set) read each object
type, profile, link type and action type of the manifest it applies one at a time, plus one
query per archived link type to see whether it still has links. Both now read each kind in
batches of 500. Measured as statements and identity-map high-water mark, and checked against
the rows written here. A manifest that names another project's link type is refused with a
409 whether it archives the link type or not; archiving used to delete it.

Run from the repository root:  python oms/test_ontology_revision_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'ontology_revision_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import production_auth  # noqa: E402
from app import models, ontology_core  # noqa: E402
from app.ontology_versioning import OntologyRevision, _checksum  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 1_000
CEILING = CORPUS + 100
STATEMENT_CEILING = 25
ROLLBACK_STATEMENT_CEILING = 80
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


client.post("/tenancy/organizations", json={"id": "revision-org", "display_name": "Revision Org"})
for project_id in ("alpha", "beta"):
    client.post("/tenancy/projects", json={"id": project_id, "organization_id": "revision-org", "display_name": project_id})

# alpha has CORPUS object types (every other one with a profile), CORPUS link types between
# them and CORPUS // 2 action types; beta has one object type and one link type of its own.
db = SessionLocal()
db.execute(models.ObjectType.__table__.insert(), [
    {"id": f"type_{i:05d}", "project_id": "alpha", "display_name": f"Type {i}", "description": None,
     "properties": {"name": {"type": "string"}, "__manager": {"status": "ACTIVE"}}, "created_at": 1, "updated_at": 1}
    for i in range(CORPUS)
] + [{"id": "beta_type", "project_id": "beta", "display_name": "Beta", "description": None, "properties": {}, "created_at": 1, "updated_at": 1}])
db.execute(ontology_core.ObjectTypeProfile.__table__.insert(), [
    {"object_type_id": f"type_{i:05d}", "api_name": f"Type{i}", "primary_key": "name", "title_key": "name", "icon": "cube",
     "color": "blue", "plural_name": None, "groups": [], "properties": {"name": {"description": f"profile {i}"}}, "created_at": 1, "updated_at": 1}
    for i in range(0, CORPUS, 2)
])
db.execute(models.LinkType.__table__.insert(), [
    {"id": f"link_{i:05d}", "project_id": "alpha", "display_name": f"Link {i}", "description": None,
     "source_object_type_id": f"type_{i:05d}", "target_object_type_id": f"type_{(i + 1) % CORPUS:05d}", "cardinality": "MANY_TO_MANY"}
    for i in range(CORPUS)
] + [{"id": "beta_link", "project_id": "beta", "display_name": "Beta link", "description": None,
      "source_object_type_id": "beta_type", "target_object_type_id": "beta_type", "cardinality": "MANY_TO_MANY"}])
db.execute(models.ActionType.__table__.insert(), [
    {"id": f"action_{i:05d}", "project_id": "alpha", "display_name": f"Action {i}", "description": None, "parameters": {}, "rules": {}}
    for i in range(CORPUS // 2)
])
# The link types link_00000..link_00099 have instances, so archiving them keeps them.
db.execute(models.ObjectInstance.__table__.insert(), [
    {"id": name, "project_id": "alpha", "object_type_id": "type_00000", "properties": {"name": name}, "created_at": 1, "updated_at": 1}
    for name in ("instance_a", "instance_b")
])
db.execute(models.LinkInstance.__table__.insert(), [
    {"id": f"instance_{i:05d}", "project_id": "alpha", "link_type_id": f"link_{i:05d}", "source_object_id": "instance_a",
     "target_object_id": "instance_b", "properties": {}, "created_at": 1}
    for i in range(100)
])
db.commit()
db.close()

# ---- Capture: one profile query per object type before; now batches of 500. ----
with StatementCount() as statements, IdentityMapWatch() as watch:
    response = client.post("/ontology/revisions/capture", json={"project_id": "alpha"})
check(response.status_code == 201, "capture status", response.text[:300])
captured = response.json()
check(statements.count <= STATEMENT_CEILING, "capture statements", statements.count)
check(watch.peak <= 3 * CORPUS + 100, "capture identity map", watch.peak)
manifest = captured["manifest"]
check(len(manifest["object_types"]) == CORPUS, "captured object types", len(manifest["object_types"]))
check(len(manifest["link_types"]) == CORPUS, "captured link types", len(manifest["link_types"]))
check(len(manifest["action_types"]) == CORPUS // 2, "captured action types", len(manifest["action_types"]))
for i, item in enumerate(manifest["object_types"]):
    check(item["id"] == f"type_{i:05d}", "capture order", item["id"])
    if i % 2 == 0:
        check(item["profile"] is not None and item["profile"]["api_name"] == f"Type{i}", "profile captured", item)
        check(item["primary_key"] == "name", "profile primary key", item)
        check(item["properties"]["name"] == {"type": "string", "description": f"profile {i}"}, "profile properties merged", item)
    else:
        check(item["profile"] is None, "no profile", item)
        check(item["properties"]["name"] == {"type": "string"}, "plain properties", item)
check(all(item["id"] != "beta_type" for item in manifest["object_types"]), "beta type not captured")

# ---- Rollback to a published manifest that updates, adds and archives. ----
target_manifest = {
    "schema_version": 1,
    "project_id": "alpha",
    "object_types": [
        {"id": f"type_{i:05d}", "display_name": f"Renamed {i}", "description": "restored", "status": "ACTIVE",
         "primary_key": "name", "title_key": "name", "properties": {"name": {"type": "string"}},
         "manager": {}, "profile": {"api_name": f"Restored{i}", "icon": "box"}}
        for i in range(CORPUS)
    ] + [
        {"id": f"new_type_{i:05d}", "display_name": f"New {i}", "status": "ACTIVE", "primary_key": "name",
         "properties": {"name": {"type": "string"}}, "manager": {}, "profile": {"api_name": f"New{i}"}}
        for i in range(CORPUS // 2)
    ],
    "link_types": [
        {"id": f"link_{i:05d}", "status": "ARCHIVED"} for i in range(0, 200)
    ] + [
        {"id": f"link_{i:05d}", "display_name": f"Kept {i}", "source_object_type_id": f"type_{i:05d}",
         "target_object_type_id": f"type_{i:05d}", "cardinality": "ONE_TO_MANY", "status": "ACTIVE"}
        for i in range(200, CORPUS)
    ] + [
        {"id": f"new_link_{i:05d}", "display_name": f"New link {i}", "source_object_type_id": f"new_type_{i:05d}",
         "target_object_type_id": f"new_type_{i:05d}", "status": "ACTIVE"}
        for i in range(CORPUS // 2)
    ],
    "action_types": [
        {"id": f"action_{i:05d}", "display_name": f"Restored action {i}", "parameters": {"p": i}, "rules": {}, "status": "ACTIVE"}
        for i in range(CORPUS // 2)
    ] + [
        {"id": f"new_action_{i:05d}", "display_name": f"New action {i}", "parameters": {}, "rules": {}, "status": "ARCHIVED"}
        for i in range(CORPUS // 4)
    ],
}


def published_revision(revision_id, number, manifest_body):
    db = SessionLocal()
    db.add(OntologyRevision(id=revision_id, project_id="alpha", revision=number, status="PUBLISHED", parent_revision_id=None,
                            branch_id=None, manifest=manifest_body, checksum=_checksum(manifest_body), validation={},
                            created_by="test", created_at=1, published_at=1))
    db.commit()
    db.close()


published_revision("target_revision", 900, target_manifest)
with StatementCount() as statements, IdentityMapWatch() as watch:
    response = client.post("/ontology/environments/production/rollback", json={"project_id": "alpha", "revision_id": "target_revision"})
check(response.status_code == 200, "rollback status", response.text[:300])
rollback_statements = statements.count
check(rollback_statements <= ROLLBACK_STATEMENT_CEILING, "rollback statements", rollback_statements)
applied = response.json()["applied"]
check(applied == {"object_types": CORPUS + CORPUS // 2, "link_types": CORPUS - 200 + CORPUS // 2,
                  "action_types": CORPUS // 2 + CORPUS // 4, "archived": 200 + CORPUS // 4}, "applied counts", applied)

db = SessionLocal()
types = {row.id: row for row in db.query(models.ObjectType).filter(models.ObjectType.project_id == "alpha").all()}
check(len(types) == CORPUS + CORPUS // 2, "object types after rollback", len(types))
profiles = {row.object_type_id: row for row in db.query(ontology_core.ObjectTypeProfile).all()}
for i in range(CORPUS):
    row = types[f"type_{i:05d}"]
    check(row.display_name == f"Renamed {i}" and row.description == "restored", "type updated", row.display_name)
    profile = profiles.get(f"type_{i:05d}")
    check(profile is not None and profile.api_name == f"Restored{i}" and profile.icon == "box", "profile restored", i)
for i in range(CORPUS // 2):
    check(f"new_type_{i:05d}" in types, "new type added", i)
    check(profiles[f"new_type_{i:05d}"].api_name == f"New{i}", "new profile added", i)
links = {row.id: row for row in db.query(models.LinkType).all()}
for i in range(200):
    check((f"link_{i:05d}" in links) == (i < 100), "archived link kept only with instances", i)
for i in range(200, CORPUS):
    check(links[f"link_{i:05d}"].display_name == f"Kept {i}" and links[f"link_{i:05d}"].cardinality == "ONE_TO_MANY", "link updated", i)
for i in range(CORPUS // 2):
    check(links[f"new_link_{i:05d}"].cardinality == "MANY_TO_MANY", "new link added", i)
check(links["beta_link"].display_name == "Beta link" and db.get(models.ObjectType, "beta_type").project_id == "beta", "beta untouched")
actions = {row.id: row for row in db.query(models.ActionType).all()}
for i in range(CORPUS // 2):
    check(actions[f"action_{i:05d}"].parameters == {"p": i}, "action restored", i)
for i in range(CORPUS // 4):
    check(actions[f"new_action_{i:05d}"].rules["__manager"]["status"] == "ARCHIVED", "new archived action", i)
db.close()

# ---- A manifest that names another project's link type is refused, archived or not. ----
for number, status in ((950, "ARCHIVED"), (960, "ACTIVE")):
    body = {"schema_version": 1, "project_id": "alpha", "object_types": [], "action_types": [], "link_types": [
        {"id": "beta_link", "status": status, "display_name": "Stolen", "source_object_type_id": "type_00000",
         "target_object_type_id": "type_00000"}]}
    published_revision(f"foreign_{number}", number, body)
    response = client.post("/ontology/environments/production/rollback", json={"project_id": "alpha", "revision_id": f"foreign_{number}"})
    check(response.status_code == 409, f"foreign link {status} refused", response.text[:300])
    db = SessionLocal()
    row = db.get(models.LinkType, "beta_link")
    check(row is not None and row.project_id == "beta" and row.display_name == "Beta link", f"beta link untouched after {status}", row)
    db.close()

print(f"ontology revision bounds: {passed} checks passed")
tmpdir.cleanup()
