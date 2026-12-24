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
that compare an object's column with its type's would otherwise lose them. Their change events
at "default" move too, so an object's history stays in one project. A link type at "default"
whose two ends now both belong to one moved-to project moves to it, with its links at
"default". Anything recorded in another real project stays where it is. The downgrade puts
nothing back: the columns hold the project either way.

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
    # A schema built without the properties column has no label to settle.
    if not {"id", "project_id", "properties"} <= {c["name"] for c in inspector.get_columns(TABLE)}:
        return
    rows = bind.execute(sa.text(f"SELECT id, project_id, properties FROM {TABLE}")).all()
    instances = inspector.has_table("object_instances")
    events = inspector.has_table("object_change_events")
    moved_to = {}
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
            moved_to[type_id] = settled_project
            if instances:
                if events:
                    # Before the objects move, so the objects are still found at "default". An
                    # event the new project already holds for the same object and version stays.
                    bind.execute(sa.text(
                        "UPDATE object_change_events SET project_id = :project WHERE project_id = 'default' "
                        "AND object_id IN (SELECT id FROM object_instances WHERE object_type_id = :id "
                        "AND (project_id = 'default' OR project_id IS NULL)) "
                        "AND NOT EXISTS (SELECT 1 FROM object_change_events AS held WHERE held.project_id = :project "
                        "AND held.object_id = object_change_events.object_id "
                        "AND held.object_version = object_change_events.object_version)"),
                        {"project": settled_project, "id": type_id})
                bind.execute(sa.text("UPDATE object_instances SET project_id = :project "
                                     "WHERE object_type_id = :id AND (project_id = 'default' OR project_id IS NULL)"),
                             {"project": settled_project, "id": type_id})
        dropped += 1
        bind.execute(sa.text(f"UPDATE {TABLE} SET project_id = :project, properties = :properties WHERE id = :id"),
                     {"project": settled_project, "properties": json.dumps(settled), "id": type_id})
    if moved_to and inspector.has_table("link_types"):
        owners = dict(bind.execute(sa.text(f"SELECT id, project_id FROM {TABLE}")).all())
        link_rows = bind.execute(sa.text("SELECT id, source_object_type_id, target_object_type_id FROM link_types "
                                         "WHERE project_id = 'default' OR project_id IS NULL")).all()
        for link_id, source, target in link_rows:
            if source not in moved_to and target not in moved_to:
                continue
            ends = {owners.get(source), owners.get(target)}
            if len(ends) != 1 or None in ends or "default" in ends:
                continue  # its ends are in two projects, or one is unknown: it stays
            project = ends.pop()
            bind.execute(sa.text("UPDATE link_types SET project_id = :project WHERE id = :id"), {"project": project, "id": link_id})
            if inspector.has_table("link_instances"):
                bind.execute(sa.text("UPDATE link_instances SET project_id = :project WHERE link_type_id = :id "
                                     "AND (project_id = 'default' OR project_id IS NULL)"), {"project": project, "id": link_id})
    log.info("object types: %d second records of the project dropped, %d of them moved from 'default'", dropped, moved)
    if conflicts:
        log.warning("object types whose two records of the project disagree, left as they are: %d (%s%s); "
                    "list them with oms/report_object_type_project_labels.py",
                    len(conflicts), ", ".join(conflicts[:20]), " and more" if len(conflicts) > 20 else "")


def downgrade() -> None:
    pass  # the column holds the project either way; the record is not written back
