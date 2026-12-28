"""Agent versions, releases and feedback (G1 of PLAN_EVALS_ROUND_2026-12-28).

- `agent_versions`: an immutable snapshot of what decides an agent's behaviour (its prompt,
  object types, actions, approval flag, tools, retrieval, model provider and model), numbered per
  agent in its project (unique with the project and the agent), with its hash, note, author and release record.
- `agent_feedback`: a thumbs up or down, with an optional comment, per person per agent run.
- `agent_tool_runs.agent_version`: the version a run used (nullable; runs before this have none).

No data migration: an agent's first version is recorded the first time it is saved, read or run
afterwards. Both tables are project-scoped like the agent's other records. 0001 builds today's
models, so a fresh chain already has the tables and the column; each step is guarded. The
downgrade drops the tables and the column and keeps the runs.

Revision ID: 0079_agent_versions
Revises: 0078_model_recordings
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0079_agent_versions"
down_revision = "0078_model_recordings"
branch_labels = None
depends_on = None

VERSIONS = "agent_versions"
FEEDBACK = "agent_feedback"
RUNS = "agent_tool_runs"
RUN_COLUMN = "agent_version"


def _columns(bind, table: str) -> set:
    inspector = sa.inspect(bind)
    if not inspector.has_table(table):
        return set()
    return {column["name"] for column in inspector.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(VERSIONS):
        op.create_table(
            "agent_versions",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("project_id", sa.String(), nullable=False),
            sa.Column("agent_id", sa.String(), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("snapshot", sa.JSON(), nullable=False),
            sa.Column("snapshot_hash", sa.String(), nullable=False),
            sa.Column("note", sa.String(), nullable=True),
            sa.Column("created_by", sa.String(), nullable=False),
            sa.Column("created_at", sa.Integer(), nullable=False),
            sa.Column("released", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("released_at", sa.Integer(), nullable=True),
            sa.Column("released_by", sa.String(), nullable=True),
            sa.Column("release_eval_run_id", sa.String(), nullable=True),
            sa.Column("release_sequence", sa.Integer(), nullable=True),
            sa.Column("releases", sa.JSON(), nullable=True),
            sa.UniqueConstraint("project_id", "agent_id", "version", name="uq_agent_versions_agent_version"),
        )
        for column in ("project_id", "agent_id"):
            op.create_index(f"ix_{VERSIONS}_{column}", VERSIONS, [column])
    if not sa.inspect(bind).has_table(FEEDBACK):
        op.create_table(
            "agent_feedback",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("project_id", sa.String(), nullable=False),
            sa.Column("agent_id", sa.String(), nullable=False),
            sa.Column("agent_run_id", sa.String(), nullable=False),
            sa.Column("agent_version", sa.Integer(), nullable=True),
            sa.Column("rating", sa.Integer(), nullable=False),
            sa.Column("comment", sa.String(), nullable=True),
            sa.Column("created_by", sa.String(), nullable=False),
            sa.Column("created_at", sa.Integer(), nullable=False),
            sa.Column("updated_at", sa.Integer(), nullable=False),
            sa.UniqueConstraint("agent_run_id", "created_by", name="uq_agent_feedback_run_author"),
        )
        for column in ("project_id", "agent_id", "agent_run_id"):
            op.create_index(f"ix_{FEEDBACK}_{column}", FEEDBACK, [column])
    columns = _columns(bind, RUNS)
    if columns and RUN_COLUMN not in columns:
        with op.batch_alter_table(RUNS) as batch:
            batch.add_column(sa.Column(RUN_COLUMN, sa.Integer(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    if RUN_COLUMN in _columns(bind, RUNS):
        with op.batch_alter_table(RUNS) as batch:
            batch.drop_column(RUN_COLUMN)
    for table in (FEEDBACK, VERSIONS):
        if sa.inspect(bind).has_table(table):
            op.drop_table(table)
