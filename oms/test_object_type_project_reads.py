"""An object type's project is read one way everywhere (T11, read side).

PLAN_MIDTERM_2026-12-24 P4. An object type records its project twice: the `project_id`
column, and `properties["__manager"]["project_id"]`, written by the ontology generator.
`semantic_scope.object_type_project` is the rule (the column, unless it was never set and
still says "default"). One module, the consumer-contract check in `ontology_runtime_v1`, let
the second record win instead, so a consumer could be told that a type its own project owns
belonged to another. This file makes the two records disagree and checks each reader, and
holds every module but `semantic_scope` to never reading the second record itself.

  python oms/test_object_type_project_reads.py
"""
import ast
import os
import sys
import tempfile
from pathlib import Path

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'object_type_project_reads.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from fastapi.testclient import TestClient  # noqa: E402

from app import models, ontology_runtime_v1, semantic_scope  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


# --- 1. No module but semantic_scope reads the second record -----------------------------------------


def manager_project_reads(path: Path):
    """Lines that read "project_id" from something that came from "__manager"."""
    tree = ast.parse(path.read_text())
    found = []

    def mentions_manager(node) -> bool:
        return any(isinstance(item, ast.Constant) and item.value == "__manager" for item in ast.walk(node))

    for function in [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module))]:
        tainted = set()
        for node in ast.walk(function):
            if isinstance(node, ast.Assign) and mentions_manager(node.value):
                tainted.update(target.id for target in node.targets if isinstance(target, ast.Name))
        for node in ast.walk(function):
            receiver = None
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get"
                    and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "project_id"):
                receiver = node.func.value
            elif (isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and node.slice.value == "project_id"
                  and isinstance(node.ctx, ast.Load)):
                receiver = node.value
            if receiver is None:
                continue
            if mentions_manager(receiver) or (isinstance(receiver, ast.Name) and receiver.id in tainted):
                found.append(node.lineno)
    return sorted(set(found))


readers = {path.name: lines for path in sorted((HERE / "app").glob("*.py"))
           if (lines := manager_project_reads(path))}
check(set(readers) == {"semantic_scope.py"}, "T11: only semantic_scope reads __manager.project_id", readers)
check(len(readers["semantic_scope.py"]) == 1, "and it reads it in one place", readers)

# --- 2. The readers agree when the two records disagree --------------------------------------------

db = SessionLocal()
# Rows as stored before D3, written past the ORM (whose writes now settle the second record).
for type_id, column, named in (("Pump", "plant_a", "plant_b"), ("Valve", "default", "plant_b"), ("Gauge", "plant_a", "")):
    properties = {"tag": {"type": "string"}}
    if named:
        properties["__manager"] = {"project_id": named}
    db.execute(models.ObjectType.__table__.insert(), [{"id": type_id, "display_name": type_id, "description": "",
                                                       "properties": properties, "project_id": column,
                                                       "created_at": 0, "updated_at": 0}])
db.commit()
types = {row.id: row for row in db.query(models.ObjectType).all()}
check(semantic_scope.object_type_project(types["Pump"]) == "plant_a", "the column wins over the second record")
check(semantic_scope.object_type_project(types["Valve"]) == "plant_b", "a column never set yields to the second record")
# D3: a new write never moves a type by its second record; the record is dropped.
db.add(models.ObjectType(id="Planted", display_name="P", description="", properties={"__manager": {"project_id": "plant_b"}},
                         project_id="default", created_at=0, updated_at=0))
db.commit()
planted = db.get(models.ObjectType, "Planted")
check(planted.project_id == "default" and planted.properties == {"__manager": {"project_id": "plant_b"}},
      "D3: a write never moves a type by its second record", (planted.project_id, planted.properties))
db.delete(planted)
db.commit()
check(semantic_scope.object_type_project(types["Gauge"]) == "plant_a", "a type with one record has that project")
check(semantic_scope.object_type_projects(db, ["Pump", "Valve", "Gauge"]) == {"Pump": "plant_a", "Valve": "plant_b", "Gauge": "plant_a"},
      "the batched read gives the same answers")


def contract(project_id, type_id):
    result = ontology_runtime_v1.validate_ontology_contract(
        db, project_id=project_id, consumer_kind="workshop", consumer_id="console", consumer_version="1",
        payload={"widgets": [{"object_type_id": type_id}]})
    return {issue["code"] for issue in result["issues"]}


check("CROSS_PROJECT_OBJECT_TYPE" not in contract("plant_a", "Pump"),
      "P4: a consumer in the type's own project is not told the type is another project's", contract("plant_a", "Pump"))
check("CROSS_PROJECT_OBJECT_TYPE" in contract("plant_b", "Pump"),
      "and a consumer in the project only the second record names is", contract("plant_b", "Pump"))
check("CROSS_PROJECT_OBJECT_TYPE" not in contract("plant_b", "Valve"), "a legacy type still belongs to the project it names")
db.close()

# --- 3. An edit cannot make the two records disagree ------------------------------------------------

client = TestClient(app)


def edit(type_id, properties, expect):
    response = client.put(f"/ontology/object-types/{type_id}", json={"properties": properties})
    check(response.status_code == expect, f"edit {type_id} {properties.get('__manager')}: {expect}", response.text[:400])
    return response


edit("Gauge", {"tag": {"type": "string"}, "__manager": {"project_id": "plant_c"}}, 403)
edit("Gauge", {"tag": {"type": "string"}, "__manager": {"project_id": "plant_a"}}, 200)
edit("Gauge", {"tag": {"type": "string"}, "note": {"type": "string"}}, 200)
edit("Valve", {"tag": {"type": "string"}}, 403)   # dropping its only record would move it to "default"
edit("Valve", {"tag": {"type": "string"}, "__manager": {"project_id": "plant_b"}, "note": {"type": "string"}}, 200)
db = SessionLocal()
valve = db.get(models.ObjectType, "Valve")
check(semantic_scope.object_type_project(valve) == "plant_b",
      "D3: a legacy type written with its record keeps its project (migration 0072 moves its column)",
      (valve.project_id, valve.properties))
pump = db.get(models.ObjectType, "Pump")
pump.description = "edited"
db.commit()
check(db.get(models.ObjectType, "Pump").properties.get("__manager") == {"project_id": "plant_b"},
      "D3: disagreeing records both stay through a write", db.get(models.ObjectType, "Pump").properties)
gauge = db.get(models.ObjectType, "Gauge")
check("__manager" not in (gauge.properties or {}), "an edit that names the type's own project stores no second record", gauge.properties)
db.close()
check(semantic_scope.settle_manager_project("default", {"__manager": {"project_id": "p", "primary_key": "k"}}, legacy=True)
      == ("p", {"__manager": {"primary_key": "k"}}, False), "a legacy row takes its record's project, and the rest of __manager stays")
check(semantic_scope.settle_manager_project("default", {"__manager": {"project_id": "p"}}) == ("default", {"__manager": {"project_id": "p"}}, False),
      "a write is not moved by the record, nor loses it")
check(semantic_scope.settle_manager_project("p", {"__manager": {"project_id": "p", "status": "A"}}) == ("p", {"__manager": {"status": "A"}}, False),
      "an agreeing record is dropped on a write")
check(semantic_scope.settle_manager_project("q", {"__manager": {"project_id": "p"}})[2] is True, "a disagreement is reported")

print(f"object type project reads: {passed} checks passed")
