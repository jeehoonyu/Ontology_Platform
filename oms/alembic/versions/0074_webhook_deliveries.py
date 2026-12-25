"""Live outbound webhooks: delivery settings and a delivery log (A3).

A webhook only ever answered from a stored mock response. It can now be marked live and
POSTed to with an HMAC signature, retried with backoff and dead-lettered. `wh_webhooks` gains:

- `live` (not null, default false): every existing webhook stays a mock.
- `url` (nullable): where a live webhook is POSTed.
- `secret_ref` (nullable): the NAME of the environment variable holding the signing secret.
  The secret itself is never stored.

`wh_deliveries` holds each event owed to a live webhook: status (pending, delivering,
delivered, dead_letter), attempts, the next attempt's time, the claim lease and a log of
every attempt. 0001 builds today's models, so a fresh chain already has both; each step is
guarded. The downgrade drops the table and the three columns.

Revision ID: 0074_webhook_deliveries
Revises: 0073_submission_measured_metrics
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0074_webhook_deliveries"
down_revision = "0073_submission_measured_metrics"
branch_labels = None
depends_on = None

WEBHOOKS = "wh_webhooks"
DELIVERIES = "wh_deliveries"


def _columns(bind, table: str) -> set:
    inspector = sa.inspect(bind)
    if not inspector.has_table(table):
        return set()
    return {column["name"] for column in inspector.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    columns = _columns(bind, WEBHOOKS)
    if columns:
        if "live" not in columns:
            with op.batch_alter_table(WEBHOOKS) as batch:
                batch.add_column(sa.Column("live", sa.Boolean(), nullable=False, server_default=sa.false()))
        if "url" not in columns:
            with op.batch_alter_table(WEBHOOKS) as batch:
                batch.add_column(sa.Column("url", sa.String(), nullable=True))
        if "secret_ref" not in columns:
            with op.batch_alter_table(WEBHOOKS) as batch:
                batch.add_column(sa.Column("secret_ref", sa.String(), nullable=True))
    if sa.inspect(bind).has_table(DELIVERIES):
        return
    op.create_table(
        "wh_deliveries",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("project_id", sa.String(), nullable=False, server_default="default"),
        sa.Column("webhook_id", sa.String(), sa.ForeignKey("wh_webhooks.id"), nullable=False),
        sa.Column("event_type", sa.String(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("source_id", sa.String(), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.Integer(), nullable=False),
        sa.Column("lease_expires_at", sa.Integer(), nullable=True),
        sa.Column("last_status_code", sa.Integer(), nullable=True),
        sa.Column("last_error", sa.String(), nullable=True),
        sa.Column("attempt_log", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.Integer(), nullable=False),
        sa.Column("delivered_at", sa.Integer(), nullable=True),
    )
    for column in ("project_id", "webhook_id", "status", "next_attempt_at"):
        op.create_index(f"ix_{DELIVERIES}_{column}", DELIVERIES, [column])


def downgrade() -> None:
    bind = op.get_bind()
    if sa.inspect(bind).has_table(DELIVERIES):
        op.drop_table(DELIVERIES)
    columns = _columns(bind, WEBHOOKS)
    for column in ("secret_ref", "url", "live"):
        if column in columns:
            with op.batch_alter_table(WEBHOOKS) as batch:
                batch.drop_column(column)
