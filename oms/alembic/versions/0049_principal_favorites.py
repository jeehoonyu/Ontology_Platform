"""Keep each principal's favorites.

GOAL_HOME H13a. A favorite survives a reload and a second browser, so it is kept by the server for
the signed-in principal (decision T): one row per principal, kind and target, in the order starred
(the integer id). The row names no project: the principal is a person, not a tenant's thing. An app
is the only kind so far (decision FH). 0001 builds today's models, so a fresh chain already has the
table, and each step here is guarded.

Revision ID: 0049_principal_favorites
Revises: 0048_media_set_project
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0049_principal_favorites"
down_revision = "0048_media_set_project"
branch_labels = None
depends_on = None

TABLE = "platform_favorites"


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        return
    op.create_table(
        "platform_favorites",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("principal_id", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("target_id", sa.String(), nullable=False),
        sa.UniqueConstraint("principal_id", "kind", "target_id", name="uq_platform_favorites_target"),
    )


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
