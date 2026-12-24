"""A model submission records what predicts for it (plan A4, GOAL_REPAIR R9).

Until now every submission predicted with the same deterministic stand-in and stored metrics
made from a hash. Training now fits a linear or logistic regression on a training dataset, or
a submission names its own HTTP model endpoint. `model_submissions` gains:

- `model_kind` (not null, default "stand_in"): "stand_in", "local_fit" or "endpoint". Every row
  written before this migration predicted with the stand-in, so every one is marked so.
- `model_artifact` (JSON, nullable): a local fit's parameters (encoder, weights), or why none
  was fitted.
- `model_endpoint` (nullable): a bring-your-own model's URL.
- `secret_ref` (nullable): the name of the environment variable holding that endpoint's bearer
  token. The token itself is never stored.

The downgrade drops all four columns.

Revision ID: 0075_model_artifacts
Revises: 0073_submission_measured_metrics
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0075_model_artifacts"
down_revision = "0073_submission_measured_metrics"
branch_labels = None
depends_on = None

TABLE = "model_submissions"
NEW_COLUMNS = (
    ("model_kind", lambda: sa.Column("model_kind", sa.String(), nullable=False, server_default="stand_in")),
    ("model_artifact", lambda: sa.Column("model_artifact", sa.JSON(), nullable=True)),
    ("model_endpoint", lambda: sa.Column("model_endpoint", sa.String(), nullable=True)),
    ("secret_ref", lambda: sa.Column("secret_ref", sa.String(), nullable=True)),
)


def _columns(bind, table: str) -> set:
    inspector = sa.inspect(bind)
    if not inspector.has_table(table):
        return set()
    return {column["name"] for column in inspector.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    columns = _columns(bind, TABLE)
    if not columns:
        return  # no table to alter (the baseline creates it)
    missing = [make() for name, make in NEW_COLUMNS if name not in columns]
    if missing:
        with op.batch_alter_table(TABLE) as batch:
            for column in missing:
                batch.add_column(column)
    bind.execute(sa.text(f"UPDATE {TABLE} SET model_kind = 'stand_in' WHERE model_kind IS NULL"))


def downgrade() -> None:
    bind = op.get_bind()
    columns = _columns(bind, TABLE)
    present = [name for name, _ in reversed(NEW_COLUMNS) if name in columns]
    if present:
        with op.batch_alter_table(TABLE) as batch:
            for name in present:
                batch.drop_column(name)
