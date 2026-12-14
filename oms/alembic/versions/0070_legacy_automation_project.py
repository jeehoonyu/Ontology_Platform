"""Give legacy automations the project their condition and effect name.

`automation_definitions` recorded no project. `runtime._legacy_automation_project_id`
worked one out on every evaluation from the object type, action type, pipeline and logic
function the row names, and nothing else did: `GET /automations` listed every tenant's
automations to anyone, and `POST /automations/{id}/run` ran any of them. The table gains a
nullable, indexed `project_id`, filled for existing rows the same way: the one project the
referenced resources share, `default` when the row names none, and nothing when they
disagree -- such a row could never run, and is reachable only by a principal who holds
every project.

Revision ID: 0070_legacy_automation_project
Revises: 0069_agent_tool_project
"""
from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op

revision = "0070_legacy_automation_project"
down_revision = "0069_agent_tool_project"
branch_labels = None
depends_on = None

TABLE = "automation_definitions"
INDEX = "ix_automation_definitions_project_id"

# (which JSON field, which key, which table holds the referenced row)
REFERENCES = (
    ("condition", "object_type_id", "object_types"),
    ("effect", "action_type_id", "action_types"),
    ("effect", "pipeline_id", "pipeline_definitions"),
    ("effect", "logic_function_id", "logic_functions"),
)


def _columns(bind, table: str) -> set:
    inspector = sa.inspect(bind)
    if not inspector.has_table(table):
        return set()
    return {column["name"] for column in inspector.get_columns(table)}


def _blob(value) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            loaded = json.loads(value)
        except ValueError:
            return {}
        return loaded if isinstance(loaded, dict) else {}
    return {}


def upgrade() -> None:
    bind = op.get_bind()
    columns = _columns(bind, TABLE)
    if not columns:
        return  # no table to alter (the baseline creates it)
    if "project_id" not in columns:
        with op.batch_alter_table(TABLE) as batch:
            batch.add_column(sa.Column("project_id", sa.String(), nullable=True))
    if INDEX not in {index["name"] for index in sa.inspect(bind).get_indexes(TABLE)}:
        op.create_index(INDEX, TABLE, ["project_id"])

    owners = {table: "project_id" in _columns(bind, table) for _, _, table in REFERENCES}
    rows = bind.execute(sa.text(
        f"SELECT id, condition, effect FROM {TABLE} WHERE project_id IS NULL")).all()
    for automation_id, condition, effect in rows:
        blobs = {"condition": _blob(condition), "effect": _blob(effect)}
        projects = set()
        for field, key, table in REFERENCES:
            resource_id = blobs[field].get(key)
            if not resource_id or not owners[table]:
                continue
            project = bind.execute(sa.text(f"SELECT project_id FROM {table} WHERE id = :id"),
                                   {"id": str(resource_id)}).scalar()
            if project:
                projects.add(str(project))
        if len(projects) > 1:
            continue  # disagreeing references: leave it unassigned
        bind.execute(sa.text(f"UPDATE {TABLE} SET project_id = :project WHERE id = :id"),
                     {"project": next(iter(projects), "default"), "id": automation_id})


def downgrade() -> None:
    bind = op.get_bind()
    if "project_id" not in _columns(bind, TABLE):
        return
    if INDEX in {index["name"] for index in sa.inspect(bind).get_indexes(TABLE)}:
        op.drop_index(INDEX, table_name=TABLE)
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_column("project_id")
