"""v2 ingestion jobs queue

Revision ID: f2b3c4d5e6f7
Revises: f1a2b3c4d5e6
Create Date: 2026-11-25 14:10:00.000000

M2 迁移：新建 ingestion_jobs 持久化异步任务表（支撑 Redis + DB 独立 Worker 消费与租约恢复）。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f2b3c4d5e6f7"
down_revision: Union[str, Sequence[str], None] = "f1a2b3c4d5e6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "ingestion_jobs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("job_type", sa.String(length=32), nullable=False, comment="ingest / vectorize_doc / vectorize_kb"),
        sa.Column("document_id", sa.Integer(), nullable=True),
        sa.Column("knowledge_base_id", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="queued", nullable=False, comment="queued / running / succeeded / failed"),
        sa.Column("stage", sa.String(length=32), server_default="queued", nullable=False, comment="当前阶段：queued / parsing / chunking / vectorizing / done / failed"),
        sa.Column("progress", sa.Integer(), server_default="0", nullable=False, comment="进度 0-100"),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False, comment="已尝试次数"),
        sa.Column("max_attempts", sa.Integer(), server_default="3", nullable=False, comment="最大尝试次数"),
        sa.Column("payload", sa.JSON(), nullable=True, comment="任务参数（如 auto_vectorize 开关）"),
        sa.Column("result", sa.JSON(), nullable=True, comment="执行结果摘要（切块数/写入向量数等）"),
        sa.Column("error_msg", sa.Text(), nullable=True, comment="失败原因（面向用户的安全文案，不含堆栈）"),
        sa.Column("worker_id", sa.String(length=64), nullable=True, comment="当前或最近执行的 worker 标识"),
        sa.Column("lease_expires_at", sa.DateTime(), nullable=True, comment="租约到期时间（超时可被回收重投）"),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["knowledge_base_id"], ["knowledge_bases.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_ingestion_jobs_job_type", "ingestion_jobs", ["job_type"], unique=False)
    op.create_index("ix_ingestion_jobs_document_id", "ingestion_jobs", ["document_id"], unique=False)
    op.create_index("ix_ingestion_jobs_knowledge_base_id", "ingestion_jobs", ["knowledge_base_id"], unique=False)
    op.create_index("ix_ingestion_jobs_created_by", "ingestion_jobs", ["created_by"], unique=False)
    op.create_index("ix_ingestion_jobs_status", "ingestion_jobs", ["status"], unique=False)
    op.create_index("ix_ingestion_jobs_lease_expires_at", "ingestion_jobs", ["lease_expires_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_ingestion_jobs_lease_expires_at", table_name="ingestion_jobs")
    op.drop_index("ix_ingestion_jobs_status", table_name="ingestion_jobs")
    op.drop_index("ix_ingestion_jobs_created_by", table_name="ingestion_jobs")
    op.drop_index("ix_ingestion_jobs_knowledge_base_id", table_name="ingestion_jobs")
    op.drop_index("ix_ingestion_jobs_document_id", table_name="ingestion_jobs")
    op.drop_index("ix_ingestion_jobs_job_type", table_name="ingestion_jobs")
    op.drop_table("ingestion_jobs")
