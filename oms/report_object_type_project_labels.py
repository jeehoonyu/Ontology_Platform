"""List the object types whose two records of their project disagree (decision D3).

Migration 0072 settles every object type's second record of its project,
`properties["__manager"]["project_id"]`, into the `project_id` column, except where the two
name different projects: there both are kept, for someone to decide which is right. This
lists those types. Reads already go by the column (`semantic_scope.object_type_project`).

To settle one, edit the type so that its `__manager` no longer names a project
(`PUT /ontology/object-types/{id}`), or, if the record is the right one, change the column
to that project first.

  DATABASE_URL=... python oms/report_object_type_project_labels.py
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import models, semantic_scope  # noqa: E402
from app.database import SessionLocal  # noqa: E402


def conflicts(db):
    found = []
    for row in db.query(models.ObjectType).order_by(models.ObjectType.id):
        _project, _properties, conflict = semantic_scope.settle_manager_project(row.project_id, row.properties, legacy=True)
        if conflict:
            found.append({"id": row.id, "column": row.project_id,
                          "second_record": semantic_scope.recorded_manager_project(row.properties)})
    return found


if __name__ == "__main__":
    with SessionLocal() as session:
        rows = conflicts(session)
    print(json.dumps({"disagreeing_object_types": len(rows), "rows": rows}, indent=2))
