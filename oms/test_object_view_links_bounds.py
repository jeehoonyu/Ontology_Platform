"""An object view reads only the links that touch the object it renders.

`GET /object-views/{type}/{id}/rendered` loaded every link the caller could see as a full
entity for each link condition on a tab and for each links widget, then kept the few that
touched the one object. It now reads only the links that touch that object, as columns,
keeping the rule that both ends are in the caller's projects. Measured as the high-water
mark of the session's identity map, and checked against the old rule worked out here.

Run from the repository root:  python oms/test_object_view_links_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'object_view_links_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
CEILING = 200
STATEMENT_CEILING = 40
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


types = {f"n_{index}": ("gauge" if index % 9 == 0 else "node") for index in range(CORPUS)}
links = []
for index in range(CORPUS - 1):
    links.append((f"chain_{index}", "next", f"n_{index}", f"n_{index + 1}"))
for index in range(1, CORPUS // 2):
    links.append((f"tree_{index}", "child", f"n_{index}", f"n_{2 * index}"))
# A link to an object that is gone, which the walk skips.
links.append(("dangling", "next", "n_5", "ghost"))

with SessionLocal() as db:
    for type_id in ("node", "gauge"):
        db.add(models.ObjectType(id=type_id, project_id="default", display_name=type_id, description="",
                                 properties={}, created_at=0, updated_at=0))
    for link_type in ("next", "child"):
        db.add(models.LinkType(id=link_type, project_id="default", display_name=link_type, description="",
                               source_object_type_id="node", target_object_type_id="node", cardinality="MANY_TO_MANY"))
    db.commit()
    db.execute(models.ObjectInstance.__table__.insert(), [
        {"id": object_id, "project_id": "default", "object_type_id": type_id, "properties": {"n": object_id},
         "lineage": {}, "created_at": 1, "updated_at": 1}
        for object_id, type_id in types.items()
    ])
    db.commit()
    db.execute(text("PRAGMA foreign_keys=OFF"))
    db.execute(models.LinkInstance.__table__.insert(), [
        {"id": link_id, "project_id": "default", "link_type_id": link_type, "source_object_id": source,
         "target_object_id": target, "properties": {}, "created_at": 1}
        for link_id, link_type, source, target in links
    ])
    db.commit()
    db.execute(text("PRAGMA foreign_keys=ON"))


view = client.post("/object-views", json={"object_type_id": "node", "form_factor": "full", "auto_publish": False})
check(view.status_code == 200, "a view is made", view.text[:300])
view_id = view.json()["id"]
always = client.post(f"/object-views/view/{view_id}/tabs", json={"tab_type": "workshop", "display_name": "Links"}).json()
children = client.post(f"/object-views/view/{view_id}/tabs", json={
    "tab_type": "workshop", "display_name": "Children",
    "conditional_visibility": {"property_conditions": [], "link_conditions": [{"link_type_id": "child", "exists": True}]},
}).json()
leaf = client.post(f"/object-views/view/{view_id}/tabs", json={
    "tab_type": "workshop", "display_name": "Leaf",
    "conditional_visibility": {"property_conditions": [], "link_conditions": [{"link_type_id": "child", "exists": False}]},
}).json()
for tab, config in ((always, {}), (children, {"link_types": ["child"]})):
    made = client.post(f"/object-views/tabs/{tab['id']}/widgets", json={"widget_type": "links", "config": config})
    check(made.status_code == 200, f"a links widget on {tab['display_name']}", made.text[:300])


def old_groups(object_id, kinds=None):
    groups = {}
    for _, kind, source, target in links:
        if kinds and kind not in kinds:
            continue
        if source == object_id:
            groups.setdefault(kind, []).append(target)
        elif target == object_id:
            groups.setdefault(kind, []).append(source)
    return {kind: sorted(items) for kind, items in groups.items()}


def has_child_link(object_id):
    return any(kind == "child" and object_id in (source, target) for _, kind, source, target in links)


for object_id in ("n_10", "n_5", "n_1", "n_2998", "n_2500", "n_1499"):
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.get(f"/object-views/node/{object_id}/rendered")
    label = f"view of {object_id}"
    check(response.status_code == 200, f"{label}: renders", response.text[:300])
    check(watch.peak <= CEILING, f"{label}: held at most {CEILING} rows, not the link table", watch.peak)
    check(statements.count <= STATEMENT_CEILING, f"{label}: at most {STATEMENT_CEILING} statements", statements.count)
    tabs = {tab["display_name"]: tab for tab in response.json()["tabs"]}
    expected_tabs = {"Links", "Children" if has_child_link(object_id) else "Leaf"}
    check(set(tabs) == expected_tabs, f"{label}: the tabs the old conditions showed", sorted(tabs))
    got = {kind: sorted(items) for kind, items in tabs["Links"]["widgets"][0]["resolved"]["links_by_type"].items()}
    check(got == old_groups(object_id), f"{label}: the same linked objects", got)
    if "Children" in tabs:
        got = {kind: sorted(items) for kind, items in tabs["Children"]["widgets"][0]["resolved"]["links_by_type"].items()}
        check(got == old_groups(object_id, {"child"}), f"{label}: the child links alone", got)

print(f"Object view links bounds verified: {passed} checks passed.")
