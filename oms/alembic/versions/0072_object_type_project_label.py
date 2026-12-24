"""Settle the second record of an object type's project (decision D3 of PLAN_MIDTERM_2026-12-24).

An object type recorded its project twice: the `project_id` column, and
`properties["__manager"]["project_id"]`, which the ontology generator wrote. Since P4 every
read goes through `semantic_scope.object_type_project`, where the column wins unless it still
says "default". This migration applies the same rule to stored rows, once, as every write now
does (`semantic_scope.settle_manager_project`):

- where the column says "default" (or nothing) and the record names a project, the column takes
  it, and the record is dropped;
- where the record agrees with the column, or names nothing, it is dropped;
- where the two name different projects, both are left as they are. Dropping either would lose
  what one record says, so an operator settles them: `python oms/report_object_type_project_labels.py`
  lists them.

The rest of `__manager` (primary and title keys, status, archived properties) stays. A type
that moves out of "default" takes with it its objects still recorded at "default": reads already
put such a row in the type's project (`semantic_scope.instance_projects`), and the many reads
that compare an object's column with its type's would otherwise lose them. An object recorded
in another real project stays where it is. The downgrade puts nothing back: the columns hold
the project either way.

Revision ID: 0072_object_type_project_label
Revises: 0071_interface_project
"""
from __future__ import annotations

import json
import logging

import sqlalchemy as sa
from alembic import op

revision = "0072_object_type_project_label"
down_revision = "0071_interface_project"
branch_labels = None
depends_on = None

TABLE = "object_types"
log = logging.getLogger("alembic.runtime.migration")


def _blob(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            loaded = json.loads(value)
        except ValueError:
            return None
        return loaded if isinstance(loaded, dict) else None
    return None


def settle(project_id, properties):
    """The rule, copied here so the migration does not change if the module does."""
    manager = properties.get("__manager") if isinstance(properties, dict) else None
    if not isinstance(manager, dict) or "project_id" not in manager:
        return project_id, properties, False
    label = str(manager.get("project_id") or "")
    column = str(project_id or "")
    if label and label != column and column not in ("", "default"):
        return project_id, properties, True
    if label and label != "default" and column in ("", "default"):
        project_id = label
    rest = {key: value for key, value in manager.items() if key != "project_id"}
    settled = {key: value for key, value in properties.items() if key != "__manager"}
    if rest:
        settled["__manager"] = rest
    return project_id or "default", settled, False


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table(TABLE):
        return
    rows = bind.execute(sa.text(f"SELECT id, project_id, properties FROM {TABLE}")).all()
    instances = inspector.has_table("object_instances")
    moved = dropped = 0
    conflicts = []
    for type_id, project_id, raw in rows:
        properties = _blob(raw)
        if properties is None:
            continue
        settled_project, settled, conflict = settle(project_id, properties)
        if conflict:
            conflicts.append(type_id)
            continue
        if settled is properties and settled_project == (project_id or "default"):
            continue
        if settled_project != (project_id or "default"):
            moved += 1
            if instances:
                bind.execute(sa.text("UPDATE object_instances SET project_id = :project "
                                     "WHERE object_type_id = :id AND (project_id = 'default' OR project_id IS NULL)"),
                             {"project": settled_project, "id": type_id})
        dropped += 1
        bind.execute(sa.text(f"UPDATE {TABLE} SET project_id = :project, properties = :properties WHERE id = :id"),
                     {"project": settled_project, "properties": json.dumps(settled), "id": type_id})
    log.info("object types: %d second records of the project dropped, %d of them moved from 'default'", dropped, moved)
    if conflicts:
        log.warning("object types whose two records of the project disagree, left as they are: %d (%s%s); "
                    "list them with oms/report_object_type_project_labels.py",
                    len(conflicts), ", ".join(conflicts[:20]), " and more" if len(conflicts) > 20 else "")


def downgrade() -> None:
    pass  # the column holds the project either way; the record is not written back
