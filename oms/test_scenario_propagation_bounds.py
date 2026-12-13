"""A scenario's propagation rules read only the links that touch the impacted objects.

`run_scenario_inline`, behind `POST /decision/scenarios`, a scenario's run and AIP's
scenario step, loaded every link of the project as a full entity for each propagation
rule, though a rule only follows links that leave or reach a seed or an overridden object.
Each rule now reads only those links, as columns in batches. Measured as the high-water
mark of the session's identity map, and checked against the old rule worked out here.

Run from the repository root:  python oms/test_scenario_propagation_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'scenario_propagation_bounds.db')}"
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


from app.decision_intelligence import run_scenario_inline  # noqa: E402

properties = {object_id: {"n": object_id} for object_id in types}


def old_run(seeds, overrides, rules):
    """The old propagation: every link of the project per rule, in table order."""
    baseline = {item: {"id": item, "properties": dict(properties[item])} for item in seeds if item in types}
    output = {key: {"id": key, "properties": dict(value["properties"])} for key, value in baseline.items()}
    for object_id, patch in overrides.items():
        if object_id not in types:
            continue
        if object_id not in output:
            output[object_id] = {"id": object_id, "properties": dict(properties[object_id])}
            baseline[object_id] = {"id": object_id, "properties": dict(properties[object_id])}
        output[object_id]["properties"].update(patch)
    for rule in rules:
        impacted = set(seeds) | set(overrides)
        direction = rule.get("direction", "both")
        for link_id, kind, source, target in links:
            if rule.get("link_type_id") and kind != rule["link_type_id"]:
                continue
            targets = []
            if direction in {"outgoing", "both"} and source in impacted:
                targets.append(target)
            if direction in {"incoming", "both"} and target in impacted:
                targets.append(source)
            for target_id in targets:
                if target_id not in types:
                    continue
                if target_id not in output:
                    baseline[target_id] = {"id": target_id, "properties": dict(properties[target_id])}
                    output[target_id] = {"id": target_id, "properties": dict(properties[target_id])}
                output[target_id]["properties"].update({**rule.get("set", {}), "scenario_impacted": True})
    return baseline, output


def trimmed(objects):
    return {key: value["properties"] for key, value in objects.items()}


CASES = [
    (["n_10"], {}, [{"direction": "both", "set": {"risk": "high"}}]),
    (["n_10"], {"n_20": {"risk": "low"}}, [{"direction": "outgoing", "link_type_id": "child", "set": {"flag": 1}}]),
    (["n_900", "n_901"], {}, [{"direction": "incoming", "set": {"x": 2}}, {"direction": "outgoing", "set": {"y": 3}}]),
    (["n_5"], {}, [{"direction": "both", "set": {"z": True}}]),
    (["n_7"], {}, [{"direction": "sideways", "set": {"z": True}}]),
    ([], {"n_3": {"a": 1}}, [{"direction": "both", "link_type_id": "next", "set": {"b": 2}}]),
]
for seeds, overrides, rules in CASES:
    label = f"{seeds} {sorted(overrides)} {[rule.get('direction') for rule in rules]}"
    with SessionLocal() as db, IdentityMapWatch() as watch, StatementCount() as statements:
        result = run_scenario_inline(db, seed_object_ids=seeds, overrides=overrides, propagation_rules=rules)
    check(watch.peak <= CEILING, f"{label}: held at most {CEILING} rows, not the link table", watch.peak)
    check(statements.count <= STATEMENT_CEILING, f"{label}: at most {STATEMENT_CEILING} statements", statements.count)
    baseline, output = old_run(seeds, overrides, rules)
    check(trimmed(result["baseline"]) == trimmed(baseline), f"{label}: the same baseline as the old rule",
          sorted(set(result["baseline"]) ^ set(baseline))[:6])
    check(trimmed(result["scenario_output"]) == trimmed(output), f"{label}: the same output as the old rule",
          sorted(set(result["scenario_output"]) ^ set(output))[:6])

print(f"Scenario propagation bounds verified: {passed} checks passed.")
