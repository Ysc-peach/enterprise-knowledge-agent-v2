"""add document freshness columns

Revision ID: a7f1c93d5b28
Revises: d9e4f1a2b3c5
Create Date: 2026-10-16 20:40:00.000000

时效字段的语义只有一条（判定实现见 `app/models/document.py::is_current`）：

    现行 ≡ superseded_by_id IS NULL AND retired_at IS NULL

四列**全部可空、无 server_default**：老数据 NULL 即"现行"，所以升级不需要回填脚本，
回退也只是删列 —— 判定逻辑无论在哪一侧，NULL 行都自洽。

⚠️ 用 `batch_alter_table` 而不是裸 `op.add_column`：MySQL 上给同一张表加四个列 +
自引用外键 + 索引，非批量模式会发多条 ALTER，中途失败就留下"加了一半"的表；
批量模式一次完成，并且顺带兼容 SQLite（`tests/test_freshness.py` 就是拿 SQLite
双向跑 upgrade/downgrade 的，不需要真 MySQL）。口径与 d64ef3cc07cc / a1c4e7f29b30 一致。

⚠️ 索引先建、外键后建：MySQL 会为外键自动找/建索引，如果先建外键，它会另起一个
同名以外的索引，之后 `alembic autogenerate` 就会把 `ix_documents_superseded_by_id`
当成"模型有、库里没有"来回折腾。downgrade 反过来必须先删外键再删索引，
否则撞 1553（"needed in a foreign key constraint"）—— 这个坑基线迁移里已经记过一次。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'a7f1c93d5b28'
down_revision: Union[str, Sequence[str], None] = 'd9e4f1a2b3c5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("documents") as batch_op:
        batch_op.add_column(sa.Column("effective_date", sa.Date(), nullable=True))
        batch_op.add_column(sa.Column("version_tag", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("superseded_by_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("retired_at", sa.DateTime(), nullable=True))
        batch_op.create_index(
            "ix_documents_superseded_by_id", ["superseded_by_id"], unique=False
        )
        batch_op.create_foreign_key(
            "fk_documents_superseded_by",
            "documents",
            ["superseded_by_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("documents") as batch_op:
        batch_op.drop_constraint("fk_documents_superseded_by", type_="foreignkey")
        batch_op.drop_index("ix_documents_superseded_by_id")
        batch_op.drop_column("retired_at")
        batch_op.drop_column("superseded_by_id")
        batch_op.drop_column("version_tag")
        batch_op.drop_column("effective_date")
