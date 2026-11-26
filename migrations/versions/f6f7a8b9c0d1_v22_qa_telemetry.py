"""v22 qa telemetry

Revision ID: f6f7a8b9c0d1
Revises: f5e6f7a8b9c0
Create Date: 2026-11-26 10:43:00.000000

M6 迁移：新建无正文 qa_telemetry 运营与 Token 成本遥测表。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f6f7a8b9c0d1"
down_revision: Union[str, Sequence[str], None] = "f5e6f7a8b9c0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "qa_telemetry",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("conversation_id", sa.Integer(), nullable=True),
        sa.Column("message_id", sa.Integer(), nullable=True),
        sa.Column("channel", sa.String(length=32), server_default="web", nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("hit", sa.Boolean(), server_default="0", nullable=False),
        sa.Column("answer_mode", sa.String(length=32), nullable=True),
        sa.Column("reranked", sa.Boolean(), server_default="0", nullable=False),
        sa.Column("rerank_degraded", sa.Boolean(), server_default="0", nullable=False),
        sa.Column("rewritten", sa.Boolean(), server_default="0", nullable=False),
        sa.Column("model", sa.String(length=64), nullable=True),
        sa.Column("input_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("output_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("total_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("estimated_cost_usd", sa.Numeric(precision=10, scale=6), server_default="0", nullable=False),
        sa.Column("ttft_ms", sa.Integer(), nullable=True),
        sa.Column("elapsed_ms", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_qa_telemetry_request_id", "qa_telemetry", ["request_id"], unique=False)
    op.create_index("ix_qa_telemetry_user_id", "qa_telemetry", ["user_id"], unique=False)
    op.create_index("ix_qa_telemetry_created_at", "qa_telemetry", ["created_at"], unique=False)
    op.create_index("ix_telemetry_user_created", "qa_telemetry", ["user_id", "created_at"], unique=False)
    op.create_index("ix_telemetry_mode_hit", "qa_telemetry", ["mode", "hit", "created_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_telemetry_mode_hit", table_name="qa_telemetry")
    op.drop_index("ix_telemetry_user_created", table_name="qa_telemetry")
    op.drop_index("ix_qa_telemetry_created_at", table_name="qa_telemetry")
    op.drop_index("ix_qa_telemetry_user_id", table_name="qa_telemetry")
    op.drop_index("ix_qa_telemetry_request_id", table_name="qa_telemetry")
    op.drop_table("qa_telemetry")
