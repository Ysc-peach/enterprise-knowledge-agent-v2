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
        sa.Column("request_id", sa.String(length=64), nullable=True, comment="全链路请求 ID（X-Request-ID）"),
        sa.Column("user_id", sa.Integer(), nullable=False, comment="提问用户 ID（无外键，避免删用户冲突）"),
        sa.Column("conversation_id", sa.Integer(), nullable=True, comment="关联会话 ID"),
        sa.Column("message_id", sa.Integer(), nullable=True, comment="关联助手消息 ID"),
        sa.Column("channel", sa.String(length=32), server_default="web", nullable=False, comment="渠道标识：web / wecom / feishu / api"),
        sa.Column("mode", sa.String(length=16), nullable=False, comment="问答路径：rag / agent / faq / catalog"),
        sa.Column("hit", sa.Boolean(), server_default="0", nullable=False, comment="是否有依据命中"),
        sa.Column("answer_mode", sa.String(length=32), nullable=True, comment="细粒度回答模式（grounded / faq / no_evidence / catalog 等）"),
        sa.Column("reranked", sa.Boolean(), server_default="0", nullable=False, comment="是否执行了重排"),
        sa.Column("rerank_degraded", sa.Boolean(), server_default="0", nullable=False, comment="重排是否发生降级"),
        sa.Column("rewritten", sa.Boolean(), server_default="0", nullable=False, comment="是否触发多轮查询改写"),
        sa.Column("model", sa.String(length=64), nullable=True, comment="实际调用的模型名称（FAQ 命中或拒答为 null）"),
        sa.Column("input_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("output_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("total_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("estimated_cost_usd", sa.Numeric(precision=10, scale=6), server_default="0", nullable=False, comment="按配置单价估算的本次调用成本（USD）"),
        sa.Column("ttft_ms", sa.Integer(), nullable=True, comment="流式首字延迟（毫秒）"),
        sa.Column("elapsed_ms", sa.Integer(), server_default="0", nullable=False, comment="端到端耗时（毫秒）"),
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
