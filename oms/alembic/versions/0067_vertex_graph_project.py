"""Give Vertex graphs a project.

A graph had no project: it was visible to a caller when every object and link it held was in
the caller's projects, so a graph holding nothing yet (a new one with no seeds, or one built
from a template over nothing) was visible to and changeable by every tenant. `vtx_graphs`
gains a nullable, indexed `project_id`. An existing graph whose seeds, nodes and links all
live in one project takes that project; one that spans projects or holds nothing keeps none
and is reachable only by a principal who holds every project until it is assigned.

Revision ID: 0067_vertex_graph_project
Revises: 0066_vertex_control_panel_project
"""
from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op

revision = "0067_vertex_graph_project"
down_revision = "0066_vertex_control_panel_project"
branch_labels = None
depends_on = None

TABLE = "vtx_graphs"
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

    rows = bind.execute(sa.text(
        f"SELECT id, seed_object_ids, nodes, edges FROM {TABLE} WHERE project_id IS NULL")).all()
    for graph_id, seeds, nodes, edges in rows:
        object_ids = {str(x) for x in _list(seeds)}
        object_ids |= {str(n.get("id")) for n in _list(nodes) if isinstance(n, dict) and n.get("id") is not None}
        link_ids = set()
        for edge in _list(edges):
            if isinstance(edge, dict):
                link_ids |= {str(x) for x in (edge.get("merged_edge_ids") or [edge.get("id")]) if x is not None}
        found = _projects(bind, "object_instances", object_ids) | _projects(bind, "link_instances", link_ids)
        if len(found) == 1 and None not in found:
            bind.execute(sa.text(f"UPDATE {TABLE} SET project_id = :project WHERE id = :id"),
                         {"project": next(iter(found)), "id": graph_id})


def downgrade() -> None:
    bind = op.get_bind()
    if "project_id" not in _columns(bind, TABLE):
        return
    if INDEX in {index["name"] for index in sa.inspect(bind).get_indexes(TABLE)}:
        op.drop_index(INDEX, table_name=TABLE)
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_column("project_id")
