"""connection_log: what "오늘의 연결" showed, for the hub penalty and later evaluation

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-03

Stores ids and scores only, never text (plan §12). Chunk references are nulled when a
chunk disappears (re-import), so exposure counts survive re-indexing of other files.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _chunk_ref(name: str) -> sa.Column:
    return sa.Column(name, sa.Integer, sa.ForeignKey("chunks.id", ondelete="SET NULL"))


def upgrade() -> None:
    op.create_table(
        "connection_log",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("input_kind", sa.String(16), nullable=False),
        sa.Column(
            "input_entry_id", sa.Integer, sa.ForeignKey("entries.id", ondelete="SET NULL")
        ),
        _chunk_ref("related_chunk_id"),
        _chunk_ref("bridge_chunk_id"),
        _chunk_ref("surprise_chunk_id"),
        sa.Column("related_score", sa.Float),
        sa.Column("surprise_score_to_input", sa.Float),
        sa.Column("surprise_score_to_bridge", sa.Float),
        sa.Column("seed", sa.Integer),
        sa.Column("generated", sa.Boolean, nullable=False, server_default=sa.false()),
    )
    op.create_index("ix_connection_log_related", "connection_log", ["related_chunk_id"])
    op.create_index("ix_connection_log_surprise", "connection_log", ["surprise_chunk_id"])


def downgrade() -> None:
    op.drop_table("connection_log")
