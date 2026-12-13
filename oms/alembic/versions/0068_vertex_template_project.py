"""Give Vertex templates a project.

A template was visible when every object type and link type it named was in the caller's
projects, so a template naming none was visible to and runnable by every tenant.
`vtx_templates` gains a nullable, indexed `project_id`. An existing template whose types all
live in one project takes it; one spanning projects or naming none keeps none and is
reachable only by a principal who holds every project until it is assigned.

Revision ID: 0068_vertex_template_project
Revises: 0067_vertex_graph_project
"""
from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op

revision = "0068_vertex_template_project"
down_revision = "0067_vertex_graph_project"
branch_labels = None
depends_on = None

TABLE = "vtx_templates"
INDEX = f"ix_{TABLE}_project_id"


def _columns(bind, table: str) -> set:
    inspector = sa.inspect(bind)
    if not inspector.has_table(table):
        return set()
    return {column["name"] for column in inspector.get_columns(table)}


def _list(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return value if isinstance(value, list) else []


def _projects(bind, table: str, ids: set) -> set:
    if not ids or "project_id" not in _columns(bind, table):
        return set()
    statement = sa.text(f"SELECT project_id FROM {table} WHERE id IN :ids").bindparams(
        sa.bindparam("ids", expanding=True))
    return {row[0] for row in bind.execute(statement, {"ids": sorted(ids)})}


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

    has_type_project = "project_id" in _columns(bind, "object_types")
    rows = bind.execute(sa.text(
        f"SELECT id, object_params, search_arounds FROM {TABLE} WHERE project_id IS NULL")).all()
    for template_id, object_params, search_arounds in rows:
        type_ids = {str(p.get("object_type_id")) for p in _list(object_params)
                    if isinstance(p, dict) and p.get("object_type_id")}
        link_ids = {str(s.get("link_type_id")) for s in _list(search_arounds)
                    if isinstance(s, dict) and s.get("link_type_id")}
        found = (_projects(bind, "object_types", type_ids) if has_type_project else set()) \
            | _projects(bind, "link_types", link_ids)
        if len(found) == 1 and None not in found:
            bind.execute(sa.text(f"UPDATE {TABLE} SET project_id = :project WHERE id = :id"),
                         {"project": next(iter(found)), "id": template_id})


def downgrade() -> None:
    bind = op.get_bind()
    if "project_id" not in _columns(bind, TABLE):
        return
    if INDEX in {index["name"] for index in sa.inspect(bind).get_indexes(TABLE)}:
        op.drop_index(INDEX, table_name=TABLE)
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_column("project_id")
