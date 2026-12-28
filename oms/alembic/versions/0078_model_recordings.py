"""Recorded model exchanges, for replay (N1 of PLAN_EVALS_ROUND_2026-12-28).

A model provider with `configuration.record` saves each chat and embedding exchange the gateway
makes with it: the request exactly as sent (after masking; no headers, so no token) and the
response. A `replay` provider answers from them by request hash, so a run against a real model
can be recorded once and checked again in CI with the same result and no network.

`model_recordings` is project-scoped like the gateway's other records. 0001 builds today's
models, so a fresh chain already has the table; the upgrade is guarded. The downgrade drops it.

Revision ID: 0078_model_recordings
Revises: 0077_spt_snapshot_project
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0078_model_recordings"
down_revision = "0077_spt_snapshot_project"
branch_labels = None
depends_on = None

TABLE = "model_recordings"
INDEXED = ("project_id", "provider_id", "recording_set", "request_hash")


def upgrade() -> None:
    bind = op.get_bind()
    if sa.inspect(bind).has_table(TABLE):
        return
    op.create_table(
        "model_recordings",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("provider_id", sa.String(), nullable=False),
        sa.Column("recording_set", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("model_name", sa.String(), nullable=True),
        sa.Column("request_hash", sa.String(), nullable=False),
        sa.Column("request", sa.JSON(), nullable=False),
        sa.Column("response", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
    )
    for column in INDEXED:
        op.create_index(f"ix_{TABLE}_{column}", TABLE, [column])


def downgrade() -> None:
    bind = op.get_bind()
    if sa.inspect(bind).has_table(TABLE):
        op.drop_table(TABLE)
