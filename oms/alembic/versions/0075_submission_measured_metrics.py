"""Mark trained metrics as placeholders and store measured ones on the submission (D5, P7).

Training stores metrics made from a hash of the objective and algorithm
(`modeling._pseudo_metric`), and the release gate's automatic checks judged those. Evaluating
a submission on data computed real metrics and kept none of them. `model_submissions` gains:

- `metrics_source` (not null, default "placeholder"): where `metrics` came from. Every row
  written before this migration was trained, so every one is a placeholder.
- `measured_evaluation` (JSON, nullable): the latest evaluation on data -- its metrics,
  marked "measured", with when, by whom and on which evaluation dataset.

An automatic check on a submission with only placeholder metrics now stays pending. The
downgrade drops both columns.

Revision ID: 0075_submission_measured_metrics
Revises: 0070_legacy_automation_project
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0075_submission_measured_metrics"
down_revision = "0070_legacy_automation_project"
branch_labels = None
depends_on = None

TABLE = "model_submissions"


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
    if "metrics_source" not in columns:
        with op.batch_alter_table(TABLE) as batch:
            batch.add_column(sa.Column("metrics_source", sa.String(), nullable=False,
                                       server_default="placeholder"))
    if "measured_evaluation" not in columns:
        with op.batch_alter_table(TABLE) as batch:
            batch.add_column(sa.Column("measured_evaluation", sa.JSON(), nullable=True))
    bind.execute(sa.text(f"UPDATE {TABLE} SET metrics_source = 'placeholder' WHERE metrics_source IS NULL"))


def downgrade() -> None:
    bind = op.get_bind()
    columns = _columns(bind, TABLE)
    for column in ("measured_evaluation", "metrics_source"):
        if column in columns:
            with op.batch_alter_table(TABLE) as batch:
                batch.drop_column(column)
