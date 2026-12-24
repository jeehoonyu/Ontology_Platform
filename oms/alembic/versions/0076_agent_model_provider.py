"""An agent's tool configuration names the model it asks (plan A1).

`agent_tool_configs` gains two nullable columns:

- `model_provider_id`: a model gateway provider in the agent's project. When it calls out
  (`configuration.external_calls_enabled`, not deterministic), `POST /aip/agents/{id}/invoke`
  asks that model with the ontology tools instead of selecting tools by keyword.
- `model_name`: the model to ask; empty means the provider's `configuration.default_model`.

Every row written before names neither, so every existing agent keeps its keyword selection.
The downgrade drops both columns.

Revision ID: 0076_agent_model_provider
Revises: 0075_model_artifacts
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0076_agent_model_provider"
down_revision = "0075_model_artifacts"
branch_labels = None
depends_on = None

TABLE = "agent_tool_configs"
NEW_COLUMNS = (
    ("model_provider_id", lambda: sa.Column("model_provider_id", sa.String(), nullable=True)),
    ("model_name", lambda: sa.Column("model_name", sa.String(), nullable=True)),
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


def downgrade() -> None:
    bind = op.get_bind()
    columns = _columns(bind, TABLE)
    present = [name for name, _ in reversed(NEW_COLUMNS) if name in columns]
    if present:
        with op.batch_alter_table(TABLE) as batch:
            for name in present:
                batch.drop_column(name)
