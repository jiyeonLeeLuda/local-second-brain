"""insight_log: what "오늘의 연결" showed per direction (연결 / 모순 / 가정)

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-07

Replaces connection_log for new rows (the old table stays for its exposure counts).
Stores ids and scores only, never text (plan §12).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _chunk_ref(name: str) -> sa.Column:
    return sa.Column(name, sa.Integer, sa.ForeignKey("chunks.id", ondelete="SET NULL"))


def upgrade() -> None:
    op.create_table(
        "insight_log",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("direction", sa.String(16), nullable=False),
        sa.Column("input_kind", sa.String(16), nullable=False),
        sa.Column(
            "input_entry_id", sa.Integer, sa.ForeignKey("entries.id", ondelete="SET NULL")
        ),
        sa.Column("evidence_kind", sa.String(8)),  # "journal" | "general" | NULL (none)
        _chunk_ref("evidence_chunk_id"),
        _chunk_ref("bridge_chunk_id"),
        sa.Column("score", sa.Float),  # evidence similarity to the concern
        sa.Column("seed", sa.Integer),
        sa.Column("generated", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("parsed", sa.Boolean, nullable=False, server_default=sa.false()),
    )
    op.create_index("ix_insight_log_evidence", "insight_log", ["evidence_chunk_id"])


def downgrade() -> None:
    op.drop_table("insight_log")
