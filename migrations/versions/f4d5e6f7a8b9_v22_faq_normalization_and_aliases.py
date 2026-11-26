"""v22 faq normalization and aliases

Revision ID: f4d5e6f7a8b9
Revises: f3c4d5e6f7a8
Create Date: 2026-11-26 10:41:00.000000

M4 迁移：knowledge_base_faqs 新增 normalized_question 与 aliases，并回填存量 FAQ 的 normalized_question。
"""

import re
import unicodedata
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f4d5e6f7a8b9"
down_revision: Union[str, Sequence[str], None] = "f3c4d5e6f7a8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_SPACE_RE = re.compile(r"\s+")
_TRAILING_PUNCT_RE = re.compile(r"[?？。\.!！；;：:\s]+$")


def _normalize(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "").strip().lower()
    s = _SPACE_RE.sub(" ", s)
    s = _TRAILING_PUNCT_RE.sub("", s).strip()
    return s[:200]


def upgrade() -> None:
    with op.batch_alter_table("knowledge_base_faqs") as batch_op:
        batch_op.add_column(
            sa.Column(
                "normalized_question",
                sa.String(length=200),
                nullable=True,
                comment="归一化问题（全半角/标点/空白/大小写归一化，加速确定性匹配）",
            )
        )
        batch_op.add_column(
            sa.Column(
                "aliases",
                sa.JSON(),
                nullable=True,
                comment="同义问法列表（每条均参与确定性归一化匹配）",
            )
        )
        batch_op.create_index(
            "ix_faq_kb_norm_q", ["knowledge_base_id", "normalized_question"], unique=False
        )

    conn = op.get_bind()
    rows = conn.execute(sa.text("SELECT id, question FROM knowledge_base_faqs")).fetchall()
    for faq_id, q in rows:
        conn.execute(
            sa.text(
                "UPDATE knowledge_base_faqs SET normalized_question = :nq WHERE id = :id"
            ),
            {"nq": _normalize(q), "id": faq_id},
        )


def downgrade() -> None:
    with op.batch_alter_table("knowledge_base_faqs") as batch_op:
        batch_op.drop_index("ix_faq_kb_norm_q")
        batch_op.drop_column("aliases")
        batch_op.drop_column("normalized_question")
