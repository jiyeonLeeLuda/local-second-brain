"""insight_log.reaction: one-tap reaction to a "오늘의 연결" answer (plan §10)

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-18

A key from app.connections.REACTIONS, never free text (plan §12).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("insight_log", sa.Column("reaction", sa.String(16)))
    op.add_column("insight_log", sa.Column("reacted_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("insight_log", "reacted_at")
    op.drop_column("insight_log", "reaction")
