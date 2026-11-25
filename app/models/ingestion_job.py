"""持久化异步摄取与向量化任务表（Redis 队列 + DB 真相）。

设计原则：
  - DB 存任务状态、进度、租约过期时间、重试次数与失败原因（即使 Redis 重启也不丢真相）；
  - Redis 仅作轻量化待消费队列通知（LPUSH / BRPOP），Worker 启动与巡检会按 lease_expires_at
    回收超时未心跳的 running 任务，避免进程崩溃导致文档永久卡在 processing。
"""

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.document import Document
    from app.models.knowledge_base import KnowledgeBase

JOB_TYPE_INGEST = "ingest"
JOB_TYPE_VECTORIZE_DOC = "vectorize_doc"
JOB_TYPE_VECTORIZE_KB = "vectorize_kb"
ALL_JOB_TYPES = (JOB_TYPE_INGEST, JOB_TYPE_VECTORIZE_DOC, JOB_TYPE_VECTORIZE_KB)

JOB_STATUS_QUEUED = "queued"
JOB_STATUS_RUNNING = "running"
JOB_STATUS_SUCCEEDED = "succeeded"
JOB_STATUS_FAILED = "failed"
ALL_JOB_STATUSES = (
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    JOB_STATUS_SUCCEEDED,
    JOB_STATUS_FAILED,
)


class IngestionJob(Base):
    __tablename__ = "ingestion_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_type: Mapped[str] = mapped_column(
        String(32), index=True, nullable=False, comment="ingest / vectorize_doc / vectorize_kb"
    )
    document_id: Mapped[int | None] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True, nullable=True
    )
    knowledge_base_id: Mapped[int] = mapped_column(
        ForeignKey("knowledge_bases.id", ondelete="CASCADE"), index=True, nullable=False
    )
    created_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True, nullable=True
    )

    status: Mapped[str] = mapped_column(
        String(16),
        default=JOB_STATUS_QUEUED,
        server_default=JOB_STATUS_QUEUED,
        index=True,
        nullable=False,
        comment="queued / running / succeeded / failed",
    )
    stage: Mapped[str] = mapped_column(
        String(32),
        default="queued",
        server_default="queued",
        nullable=False,
        comment="当前阶段：queued / parsing / chunking / vectorizing / done / failed",
    )
    progress: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False, comment="进度 0-100"
    )
    attempts: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False, comment="已尝试次数"
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer, default=3, server_default="3", nullable=False, comment="最大尝试次数"
    )

    payload: Mapped[dict | None] = mapped_column(
        JSON, nullable=True, comment="任务参数（如 auto_vectorize 开关）"
    )
    result: Mapped[dict | None] = mapped_column(
        JSON, nullable=True, comment="执行结果摘要（切块数/写入向量数等）"
    )
    error_msg: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="失败原因（面向用户的安全文案，不含堆栈）"
    )

    worker_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="当前或最近执行的 worker 标识"
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime, index=True, nullable=True, comment="租约到期时间（超时可被回收重投）"
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )

    document: Mapped["Document | None"] = relationship(back_populates="ingestion_jobs")
    knowledge_base: Mapped["KnowledgeBase"] = relationship(back_populates="ingestion_jobs")

    def __repr__(self) -> str:
        return (
            f"<IngestionJob id={self.id} type={self.job_type!r} "
            f"status={self.status!r} doc={self.document_id} kb={self.knowledge_base_id}>"
        )
