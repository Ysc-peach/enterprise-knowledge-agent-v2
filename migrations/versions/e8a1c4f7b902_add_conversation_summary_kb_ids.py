"""add conversation summary_kb_ids

Revision ID: e8a1c4f7b902
Revises: a7f1c93d5b28
Create Date: 2026-11-13 10:00:00.000000

摘要正文是一段压出来的话，不带 kb id。撤权判定原先只能回查 `summary_upto_id`
范围内的消息行，而那些行会被 `_trim_messages` 永久删掉 —— 证据一没，撤权前压出来的
旧摘要就重新拼进提示词了。这一列把"摘要触及哪些库"随摘要一起存下来，判定不再依赖
消息行还在不在。

可空且**不做数据回填**：存量行保持 NULL = 出处不可证明，读侧一律不拼、写侧在下一次摘要
刷新时从筛过的轮次重建（见 `conversation_service`）。一次性 UPDATE 全表反而危险：
那需要按会话逐条扫消息，而覆盖范围的**起点从来没记过**、被裁剪删掉的证据行也不会回来 ——
扫出来的"干净"是猜的，写进这一列等于把洞**固化**（2026-11-14 评审修正了原先的"退回扫描 + 懒回填"）。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e8a1c4f7b902'
down_revision: Union[str, Sequence[str], None] = 'a7f1c93d5b28'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'conversations',
        sa.Column('summary_kb_ids', sa.JSON(), nullable=True,
                  comment='摘要内容触及的知识库 id（撤权判定用；NULL=存量未知）'),
    )


def downgrade() -> None:
    """Downgrade schema.

    套 `batch_alter_table` 的理由与 d64ef3ce07cc 相同：SQLite（测试库）不支持原生
    DROP COLUMN，batch 模式在 MySQL 上退化为普通 ALTER，两边都能跑。

    ⚠️ 降级会**丢掉覆盖面**：回到 NULL 之后，那些证据行已被裁剪删掉的会话，
    其旧摘要会重新变成"判不出来源"。降级前先想清楚这一点。
    """
    with op.batch_alter_table('conversations') as batch:
        batch.drop_column('summary_kb_ids')