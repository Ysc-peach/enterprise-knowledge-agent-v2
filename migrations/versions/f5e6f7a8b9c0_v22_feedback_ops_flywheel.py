"""v22 feedback ops flywheel

Revision ID: f5e6f7a8b9c0
Revises: f4d5e6f7a8b9
Create Date: 2026-11-26 10:42:00.000000

M5 迁移：message_feedbacks 扩展 Bad Case 运营处置字段（status / handled_by / handled_at / resolution_note / linked_faq_id）。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f5e6f7a8b9c0"
down_revision: Union[str, Sequence[str], None] = "f4d5e6f7a8b9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("message_feedbacks") as batch_op:
        batch_op.add_column(
            sa.Column(
                "status",
                sa.String(length=24),
                server_default="open",
                nullable=False,
                comment="运营处置状态：open / resolved_faq / resolved_doc / exported_eval / ignored",
            )
        )
        batch_op.add_column(
            sa.Column("handled_by", sa.Integer(), nullable=True, comment="处理人 user_id（无外键，同审计表口径）")
        )
        batch_op.add_column(
            sa.Column("handled_at", sa.DateTime(), nullable=True, comment="最近一次处置时间")
        )
        batch_op.add_column(
            sa.Column("resolution_note", sa.String(length=500), nullable=True, comment="运营处理备注")
        )
        batch_op.add_column(
            sa.Column("linked_faq_id", sa.Integer(), nullable=True, comment="一键转 FAQ 后关联的 FAQ ID")
        )
        batch_op.create_index(
            "ix_feedback_rating_status", ["rating", "status", "created_at"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("message_feedbacks") as batch_op:
        batch_op.drop_index("ix_feedback_rating_status")
        batch_op.drop_column("linked_faq_id")
        batch_op.drop_column("resolution_note")
        batch_op.drop_column("handled_at")
        batch_op.drop_column("handled_by")
        batch_op.drop_column("status")
