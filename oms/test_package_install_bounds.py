"""Installing or rolling back an ontology package reads the rows it may touch in batches.

`POST /ontology-packages/{package_id}/versions/{version}/install` looked up, for every object
type in the manifest, the type, its profile and its ownership record, and for every link and
action type the type and its ownership record: three or four statements per resource. Rolling
an installation back did the same, and counted the live objects of each type it would remove
one type at a time. Both now read each kind in batches of 500 before they write. Measured as
the number of statements for a first install, an upgrade over it, an install refused for a type
the package does not own, a rollback and a refused rollback, and checked against the rows
worked out here.

Run from the repository root:  python oms/test_package_install_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'package_install_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models  # noqa: E402
from app import ontology_core  # noqa: E402
from app.ontology_packages import OntologyPackageInstallation, OntologyPackageResource  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
CEILING = 3_100
STATEMENT_CEILING = 60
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
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:400]}")
    return response.json() if response.content else {}


ok(client.post("/tenancy/organizations", json={"id": "pkg-org", "display_name": "Package Org"}), "organization", 201)
for project_id in ("source", "target"):
    ok(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "pkg-org", "display_name": project_id}),
       f"project {project_id}", 201)
ok(client.post("/ontology-packages", json={"id": "big", "organization_id": "pkg-org", "owning_project_id": "source",
                                            "display_name": "Big package"}), "package", 201)

OBJECTS, LINKS, ACTIONS = 400, 300, 300


def manifest(tag, objects):
    object_types = []
    for i in range(objects):
        item = {"id": f"type_{i:04d}", "display_name": f"Type {i} {tag}", "description": f"d{i}",
                "properties": {"key": {"type": "string"}, "n": {"type": "number"}}, "primary_key": "key"}
        if i % 2 == 0:
            item["profile"] = {"api_name": f"Type{i}", "primary_key": "key", "title_key": "key", "icon": "box",
                               "color": "#123456", "plural_name": f"Types {i} {tag}", "groups": [tag], "properties": {}}
        object_types.append(item)
    link_types = [{"id": f"link_{i:04d}", "display_name": f"Link {i} {tag}", "description": None,
                   "source_object_type_id": f"type_{i % objects:04d}", "target_object_type_id": f"type_{(i * 7) % objects:04d}",
                   "cardinality": "MANY_TO_MANY"} for i in range(LINKS)]
    action_types = [{"id": f"act_{i:04d}", "display_name": f"Act {i} {tag}", "description": None,
                     "parameters": {"p": {"type": "string"}}, "rules": {"tag": tag}} for i in range(ACTIONS)]
    return {"schema_version": 1, "package_id": "big", "object_types": object_types, "link_types": link_types,
            "action_types": action_types, "dependencies": []}


def publish(version, body):
    made = ok(client.post("/ontology-packages/big/versions", json={"version": version, "manifest": body}),
              f"create {version}", 201)
    ok(client.post(f"/ontology-packages/big/versions/{version}/publish", json={"expected_checksum": made["checksum"]}),
       f"publish {version}")


def install(version, namespace, expect=201):
    with StatementCount() as statements, IdentityMapWatch() as watch:
        result = ok(client.post(f"/ontology-packages/big/versions/{version}/install",
                                json={"target_project_id": "target", "namespace": namespace}), f"install {version}", expect)
    check(statements.count <= STATEMENT_CEILING, f"statements to install {version}", statements.count)
    check(watch.peak <= CEILING, f"identity map peak to install {version}", watch.peak)
    return result, statements.count


def check_installed(body, version, installation_id, namespace="ns"):
    with SessionLocal() as db:
        types = {row.id: row for row in db.query(models.ObjectType).filter(models.ObjectType.project_id == "target")}
        profiles = {row.object_type_id: row for row in db.query(ontology_core.ObjectTypeProfile)}
        links = {row.id: row for row in db.query(models.LinkType).filter(models.LinkType.project_id == "target")}
        actions = {row.id: row for row in db.query(models.ActionType).filter(models.ActionType.project_id == "target")}
        owned = {(row.resource_type, row.resource_id): row for row in db.query(OntologyPackageResource)}
        for item in body["object_types"]:
            rid = f"{namespace}__{item['id']}"
            row = types.get(rid)
            check(row is not None and row.display_name == item["display_name"], f"type {rid}")
            check(row.properties["__package"]["version"] == version, f"type {rid} version")
            check(row.properties["__manager"]["primary_key"] == "key", f"type {rid} key")
            if "profile" in item:
                check(profiles[rid].plural_name == item["profile"]["plural_name"], f"profile {rid}")
            else:
                check(rid not in profiles, f"no profile {rid}")
            check(owned[("object_type", rid)].installation_id == installation_id, f"type {rid} owned")
        for item in body["link_types"]:
            rid = f"{namespace}__{item['id']}"
            row = links[rid]
            check((row.display_name, row.source_object_type_id, row.target_object_type_id)
                  == (item["display_name"], f"{namespace}__{item['source_object_type_id']}", f"{namespace}__{item['target_object_type_id']}"),
                  f"link {rid}")
            check(owned[("link_type", rid)].installation_id == installation_id, f"link {rid} owned")
        for item in body["action_types"]:
            rid = f"{namespace}__{item['id']}"
            check(actions[rid].display_name == item["display_name"] and actions[rid].rules["tag"] == item["rules"]["tag"],
                  f"action {rid}")
            check(owned[("action_type", rid)].installation_id == installation_id, f"action {rid} owned")
        check(len(owned) == len(body["object_types"]) + LINKS + ACTIONS, "ownership rows", len(owned))


# A first install creates every resource.
v1 = manifest("v1", OBJECTS)
publish("1.0.0", v1)
first, first_count = install("1.0.0", "ns")
check(len(first["installed_resources"]) == OBJECTS + LINKS + ACTIONS, "resources installed")
check_installed(v1, "1.0.0", first["id"])

# An upgrade updates every resource it owns and adds twenty new types.
v2 = manifest("v2", OBJECTS + 20)
publish("2.0.0", v2)
second, second_count = install("2.0.0", "ns")
check(second["previous_installation_id"] == first["id"], "upgrade supersedes the first install")
check_installed(v2, "2.0.0", second["id"])
with SessionLocal() as db:
    prior = {(p["resource_type"], p["resource_id"]): p for p in
             db.get(OntologyPackageInstallation, second["id"]).prior_state}
check(prior[("object_type", "ns__type_0000")]["state"]["display_name"] == "Type 0 v1", "prior state of an updated type")
check(prior[("object_type", "ns__type_0000")]["profile_state"]["plural_name"] == "Types 0 v1", "prior profile state")
check(prior[("object_type", "ns__type_0401")]["state"] is None, "no prior state for a new type")
check(prior[("link_type", "ns__link_0000")]["state"]["display_name"] == "Link 0 v1", "prior state of a link")

# A type at the same id the package does not own refuses the install, and nothing is written.
with SessionLocal() as db:
    db.add(models.ObjectType(id="other__type_0399", project_id="target", display_name="Theirs", description=None,
                             properties={}, created_at=1, updated_at=1))
    db.commit()
publish("3.0.0", manifest("v3", OBJECTS))
refused, refused_count = install("3.0.0", "other", expect=409)
check(refused["detail"]["resource_id"] == "other__type_0399", "refusal names the type", refused)
with SessionLocal() as db:
    check(db.query(models.ObjectType).filter(models.ObjectType.id.like("other__%")).count() == 1, "refused install wrote nothing")
    check(db.get(models.ObjectType, "other__type_0399").display_name == "Theirs", "their type untouched")



def rollback(installation_id, expect=200):
    with StatementCount() as statements, IdentityMapWatch() as watch:
        result = ok(client.post(f"/ontology-package-installations/{installation_id}/rollback", json={}),
                    f"roll back {installation_id}", expect)
    check(statements.count <= STATEMENT_CEILING, "statements to roll back", statements.count)
    check(watch.peak <= 2 * CEILING, "identity map peak to roll back", watch.peak)
    return result, statements.count


# Rolling the upgrade back restores the first install: its names, its profiles, its ownership,
# and the twenty types the upgrade added are gone.
undone, rollback_count = rollback(second["id"])
check(undone["status"] == "ROLLED_BACK" and undone["restored_installation_id"] == first["id"], "upgrade rolled back", undone)
check_installed(v1, "1.0.0", first["id"])
with SessionLocal() as db:
    check(db.query(models.ObjectType).filter(models.ObjectType.id.in_([f"ns__type_{i:04d}" for i in range(OBJECTS, OBJECTS + 20)])).count() == 0,
          "types the upgrade added are removed")
    check(db.query(ontology_core.ObjectTypeProfile).filter(ontology_core.ObjectTypeProfile.object_type_id == "ns__type_0400").count() == 0,
          "profiles the upgrade added are removed")
    check(db.get(OntologyPackageInstallation, first["id"]).status == "ACTIVE", "first install active again")

# A rollback that would remove a type with live objects is refused and names the first such type.
fresh, _ = install("1.0.0", "ns2")
with SessionLocal() as db:
    for n, type_id in enumerate(("ns2__type_0005", "ns2__type_0003", "ns2__type_0003")):
        db.add(models.ObjectInstance(id=f"live_{n}", project_id="target",
                                     object_type_id=type_id, properties={}, created_at=1, updated_at=1))
    db.commit()
blocked, blocked_count = rollback(fresh["id"], expect=409)
check(blocked["detail"]["resource_id"] == "ns2__type_0003" and blocked["detail"]["object_count"] == 2,
      "refusal names the first type with live objects", blocked)
with SessionLocal() as db:
    check(db.get(OntologyPackageInstallation, fresh["id"]).status == "ACTIVE", "refused rollback changed nothing")

# Capturing a version from live types reads the named types, their profiles and the named
# action types in batches.
with SessionLocal() as db:
    db.execute(models.ObjectType.__table__.insert(), [
        {"id": f"src_{i:04d}", "project_id": "source", "display_name": f"Source {i}", "description": None,
         "properties": {"k": {"type": "string"}, "__manager": {"primary_key": "k"}}, "created_at": 1, "updated_at": 1}
        for i in range(OBJECTS)])
    db.execute(ontology_core.ObjectTypeProfile.__table__.insert(), [
        {"object_type_id": f"src_{i:04d}", "api_name": f"Src{i}", "primary_key": "k", "title_key": "k", "icon": None,
         "color": None, "plural_name": f"Sources {i}", "groups": [], "properties": {}, "created_at": 1, "updated_at": 1}
        for i in range(0, OBJECTS, 2)])
    db.execute(models.ActionType.__table__.insert(), [
        {"id": f"src_act_{i:04d}", "project_id": "source", "display_name": f"Source act {i}", "description": None,
         "parameters": {}, "rules": {"n": i}} for i in range(ACTIONS)])
    db.commit()
with StatementCount() as statements:
    captured = ok(client.post("/ontology-packages/big/versions/capture", json={
        "version": "9.0.0", "object_type_ids": [f"src_{i:04d}" for i in range(OBJECTS)],
        "action_type_ids": [f"src_act_{i:04d}" for i in range(ACTIONS)]}), "capture", 201)
capture_count = statements.count
check(capture_count <= STATEMENT_CEILING, "statements to capture", capture_count)
captured_types = captured["manifest"]["object_types"]
check([t["id"] for t in captured_types] == [f"src_{i:04d}" for i in range(OBJECTS)], "captured types in order")
for i, item in enumerate(captured_types):
    check(item["primary_key"] == "k" and "__manager" not in item["properties"], f"captured {item['id']}")
    check((item["profile"] or {}).get("plural_name") == (f"Sources {i}" if i % 2 == 0 else None), f"captured profile {item['id']}")
check([a["rules"]["n"] for a in captured["manifest"]["action_types"]] == list(range(ACTIONS)), "captured actions in order")
ok(client.post("/ontology-packages/big/versions/capture", json={"version": "9.0.1", "object_type_ids": ["src_0001", "nope"]}),
   "capture of a missing type", 404)

print(f"PACKAGE INSTALL BOUNDS verified: {passed} checks; statements {first_count}, {second_count}, {refused_count}, "
      f"rollback {rollback_count}, refused rollback {blocked_count}, capture {capture_count}.")
