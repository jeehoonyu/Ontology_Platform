"""File sources: another project's output file, connected in one step and kept current.

- `file_sources`: one CSV, JSON or JSON Lines file tied to one object type in a project, with
  its key columns, the id prefix of its objects, its parent (a list inside another source's
  file), the path the sender read (kept for `watch`, never
  opened by the server), the hash of the last content and the last sync's status and counts.

Project-scoped like the project's other records. 0001 builds today's models, so a fresh chain
already has the table; the step is guarded. The downgrade drops the table and leaves the objects
the sources wrote.

Revision ID: 0080_file_sources
Revises: 0079_agent_versions
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0080_file_sources"
down_revision = "0079_agent_versions"
branch_labels = None
depends_on = None

TABLE = "file_sources"


def upgrade() -> None:
    bind = op.get_bind()
    if sa.inspect(bind).has_table(TABLE):
        return
    op.create_table(
        "file_sources",  # named here, not by TABLE, so test_schema_identity sees the explicit step
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("display_name", sa.String(), nullable=False),
        sa.Column("object_type_id", sa.String(), nullable=False),
        sa.Column("format", sa.String(), nullable=False),
        sa.Column("key_fields", sa.JSON(), nullable=False),
        sa.Column("key_inferred", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("records_path", sa.String(), nullable=True),
        sa.Column("id_prefix", sa.String(), nullable=False),
        sa.Column("location", sa.String(), nullable=True),
        sa.Column("parent_id", sa.String(), nullable=True),
        sa.Column("owns_type", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("content_hash", sa.String(), nullable=True),
        sa.Column("row_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_status", sa.String(), nullable=False),
        sa.Column("last_error", sa.JSON(), nullable=True),
        sa.Column("last_counts", sa.JSON(), nullable=False),
        sa.Column("last_synced_at", sa.Integer(), nullable=True),
        sa.Column("last_changed_at", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.String(), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.Integer(), nullable=False),
    )
    op.create_index("ix_file_sources_project_id", TABLE, ["project_id"])
    op.create_index("ix_file_sources_object_type_id", TABLE, ["object_type_id"])
    op.create_index("ix_file_sources_parent_id", TABLE, ["parent_id"])


def downgrade() -> None:
    bind = op.get_bind()
    if sa.inspect(bind).has_table(TABLE):
        op.drop_index("ix_file_sources_parent_id", table_name=TABLE)
        op.drop_index("ix_file_sources_object_type_id", table_name=TABLE)
        op.drop_index("ix_file_sources_project_id", table_name=TABLE)
        op.drop_table(TABLE)
