"""v2 parent chunks and doc lifecycle fields

Revision ID: f1a2b3c4d5e6
Revises: e8a1c4f7b902
Create Date: 2026-11-25 14:00:00.000000

M1 迁移：
  1. 新建 document_parent_chunks 表（Parent-Child 检索模型预留）；
  2. document_chunks 新增 parent_id（FK -> document_parent_chunks.id, ON DELETE SET NULL）与 section_path；
  3. documents 新增 content_hash、vector_status、vectorized_at、source_type、source_uri、storage_key；
  4. knowledge_bases 新增 domain_words（知识库专有词典 JSON）。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f1a2b3c4d5e6"
down_revision: Union[str, Sequence[str], None] = "e8a1c4f7b902"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "document_parent_chunks",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("document_id", sa.Integer(), nullable=False),
        sa.Column("parent_index", sa.Integer(), nullable=False, comment="在文档内的父块序号，从 0 开始"),
        sa.Column("section_path", sa.String(length=512), nullable=True, comment="所属章节路径，如 总则 > 考勤制度"),
        sa.Column("page_number", sa.Integer(), nullable=True, comment="起始页码（PDF 从 1 开始；纯文本为 NULL）"),
        sa.Column("content", sa.Text(), nullable=False, comment="父块完整正文"),
        sa.Column("char_count", sa.Integer(), nullable=False, comment="父块字符数"),
        sa.Column("meta", sa.JSON(), nullable=True, comment="预留扩展：来源、标题层级等"),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("document_id", "parent_index", name="uq_doc_parent_index"),
    )
    op.create_index(
        "ix_document_parent_chunks_document_id",
        "document_parent_chunks",
        ["document_id"],
        unique=False,
    )

    with op.batch_alter_table("document_chunks") as batch:
        batch.add_column(
            sa.Column(
                "parent_id",
                sa.Integer(),
                nullable=True,
                comment="所属父块 id（V2.1 Parent-Child 检索用；旧数据为 NULL）",
            )
        )
        batch.add_column(
            sa.Column(
                "section_path",
                sa.String(length=512),
                nullable=True,
                comment="所属章节路径，如 总则 > 考勤制度",
            )
        )
        batch.create_index("ix_document_chunks_parent_id", ["parent_id"], unique=False)
        batch.create_foreign_key(
            "fk_document_chunks_parent_id",
            "document_parent_chunks",
            ["parent_id"],
            ["id"],
            ondelete="SET NULL",
        )

    with op.batch_alter_table("documents") as batch:
        batch.add_column(
            sa.Column(
                "content_hash",
                sa.String(length=64),
                nullable=True,
                comment="文件 SHA256 哈希（同库去重/版本识别）",
            )
        )
        batch.add_column(
            sa.Column(
                "vector_status",
                sa.String(length=16),
                server_default="none",
                nullable=False,
                comment="none / processing / indexed / failed",
            )
        )
        batch.add_column(
            sa.Column(
                "vectorized_at",
                sa.DateTime(),
                nullable=True,
                comment="最近一次向量化完成时间",
            )
        )
        batch.add_column(
            sa.Column(
                "source_type",
                sa.String(length=32),
                server_default="upload",
                nullable=False,
                comment="来源类型：upload / connector",
            )
        )
        batch.add_column(
            sa.Column(
                "source_uri",
                sa.String(length=1024),
                nullable=True,
                comment="外部来源标识（DocumentConnector 预留）",
            )
        )
        batch.add_column(
            sa.Column(
                "storage_key",
                sa.String(length=512),
                nullable=True,
                comment="StorageBackend 对象键（如 {kb_id}/{stored_name}）",
            )
        )
        batch.create_index("ix_documents_content_hash", ["content_hash"], unique=False)
        batch.create_index("ix_documents_vector_status", ["vector_status"], unique=False)

    with op.batch_alter_table("knowledge_bases") as batch:
        batch.add_column(
            sa.Column(
                "domain_words",
                sa.JSON(),
                nullable=True,
                comment="知识库专有词典（V2.1 领域词注入预留）",
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("knowledge_bases") as batch:
        batch.drop_column("domain_words")

    with op.batch_alter_table("documents") as batch:
        batch.drop_index("ix_documents_vector_status")
        batch.drop_index("ix_documents_content_hash")
        batch.drop_column("storage_key")
        batch.drop_column("source_uri")
        batch.drop_column("source_type")
        batch.drop_column("vectorized_at")
        batch.drop_column("vector_status")
        batch.drop_column("content_hash")

    with op.batch_alter_table("document_chunks") as batch:
        batch.drop_constraint("fk_document_chunks_parent_id", type_="foreignkey")
        batch.drop_index("ix_document_chunks_parent_id")
        batch.drop_column("section_path")
        batch.drop_column("parent_id")

    op.drop_index("ix_document_parent_chunks_document_id", table_name="document_parent_chunks")
    op.drop_table("document_parent_chunks")
