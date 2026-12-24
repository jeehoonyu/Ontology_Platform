"""A dataset's project is read in one place, and the column wins (T11, DataAsset side).

PLAN_MIDTERM_2026-12-24 P28. A dataset records its project twice: the `project_id` column and,
for datasets made before projects were first-class, `asset_schema["project_id"]`. Four modules
(modeling, model monitors, model evaluation and Pipeline Builder's dataset writes) read the
marker alone. A dataset whose writer set only the column, as the ontology generator and the data
plane do, was "default" to them: refused to its own project's objectives and monitors, and
accepted by a default-project one, which then read another project's rows. Every reader now goes
through `semantic_scope.asset_project`, and this test holds every module to that.

  python oms/test_asset_project_reads.py
"""
import ast
import os
import sys
import tempfile
from pathlib import Path

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'asset_project.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from fastapi import HTTPException  # noqa: E402

from app import connectivity, modeling, modeling_evaluation_ops, modelops, models, semantic_scope  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402,F401

passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


# --- 1. No module but semantic_scope reads a stored dataset's marker --------------------------------

def marker_reads(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get"
                and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "project_id"):
            continue
        source = ast.unparse(node.func.value)
        # A stored row's marker: `row.asset_schema` or `getattr(row, "asset_schema")`. A snapshot
        # row read as a dict (`row.get("asset_schema")`) is input being imported, not a stored row.
        if ".asset_schema" in source or ("getattr" in source and "asset_schema" in source):
            found.append(f"{path.name}:{node.lineno}")
    return found


readers = [hit for path in sorted((HERE / "app").glob("*.py")) if path.name != "semantic_scope.py" for hit in marker_reads(path)]
check(not readers, "T11: no module reads a stored dataset's project marker but semantic_scope", readers)

# --- 2. The column wins; the marker is the fallback --------------------------------------------------


class Row:
    def __init__(self, project_id, asset_schema):
        self.project_id, self.asset_schema = project_id, asset_schema


check(semantic_scope.asset_project(Row("p1", {})) == "p1", "a dataset with only the column belongs to its column's project")
check(semantic_scope.asset_project(Row("p1", {"project_id": "p2"})) == "p1", "the column wins where it says anything")
check(semantic_scope.asset_project(Row("default", {"project_id": "legacy"})) == "legacy", "the marker is read where the column was never set")
check(semantic_scope.asset_project(Row(None, None)) == "default", "and neither makes it default")

# --- 3. Each reader that used the marker alone now gets it right ------------------------------------

with SessionLocal() as db:
    db.add(models.DataAsset(id="ds_p1", project_id="p1", display_name="p1 data", kind="dataset", asset_schema={},
                            records=[], created_at=0, updated_at=0))
    db.commit()
    for label, refuse in (("modeling", lambda pid: modeling._assert_asset_project(db, "ds_p1", pid)),
                          ("model evaluation", lambda pid: modeling_evaluation_ops._assert_asset_project(db, "ds_p1", pid)),
                          ("model monitors", lambda pid: modelops._assert_asset_project(db, "ds_p1", pid))):
        refuse("p1")
        check(True, f"{label}: a column-only dataset serves its own project")
        try:
            refuse("default")
            check(False, f"{label}: and is refused to the default project")
        except HTTPException as exc:
            check(exc.status_code in (403, 409), f"{label}: and is refused to the default project, whose rows it is not")
    check(modeling._asset_project_id(db, "ds_p1") == "p1" and connectivity._asset_project(db.get(models.DataAsset, "ds_p1")) == "p1",
          "and the other readers say p1")

print(f"asset project reads: {passed} checks passed")
