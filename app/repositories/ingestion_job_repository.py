"""异步摄取/向量化任务的数据访问层。"""

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.ingestion_job import (
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    IngestionJob,
)


def create(
    db: Session,
    *,
    job_type: str,
    knowledge_base_id: int,
    document_id: int | None = None,
    created_by: int | None = None,
    payload: dict | None = None,
    max_attempts: int = 3,
) -> IngestionJob:
    job = IngestionJob(
        job_type=job_type,
        knowledge_base_id=knowledge_base_id,
        document_id=document_id,
        created_by=created_by,
        status=JOB_STATUS_QUEUED,
        stage="queued",
        progress=0,
        attempts=0,
        max_attempts=max_attempts,
        payload=payload,
    )
    db.add(job)
    db.flush()
    return job


def get_by_id(db: Session, job_id: int) -> IngestionJob | None:
    return db.get(IngestionJob, job_id)


def list_jobs(
    db: Session,
    *,
    kb_ids: list[int] | None = None,
    status: str | None = None,
    document_id: int | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[IngestionJob]:
    if kb_ids == []:
        return []
    stmt = select(IngestionJob)
    if kb_ids is not None:
        stmt = stmt.where(IngestionJob.knowledge_base_id.in_(kb_ids))
    if status:
        stmt = stmt.where(IngestionJob.status == status)
    if document_id is not None:
        stmt = stmt.where(IngestionJob.document_id == document_id)
    stmt = stmt.order_by(IngestionJob.id.desc()).offset(offset).limit(limit)
    return list(db.scalars(stmt))


def count_by_status(
    db: Session, *, kb_ids: list[int] | None = None
) -> dict[str, int]:
    if kb_ids == []:
        return {}
    stmt = select(IngestionJob.status, func.count(IngestionJob.id)).group_by(IngestionJob.status)
    if kb_ids is not None:
        stmt = stmt.where(IngestionJob.knowledge_base_id.in_(kb_ids))
    return {status: int(cnt) for status, cnt in db.execute(stmt).all()}


def find_stale_running(db: Session, *, now: datetime) -> list[IngestionJob]:
    stmt = (
        select(IngestionJob)
        .where(IngestionJob.status == JOB_STATUS_RUNNING)
        .where(IngestionJob.lease_expires_at.is_not(None))
        .where(IngestionJob.lease_expires_at < now)
        .order_by(IngestionJob.id.asc())
    )
    return list(db.scalars(stmt))


def find_queued(db: Session, *, limit: int = 100) -> list[IngestionJob]:
    stmt = (
        select(IngestionJob)
        .where(IngestionJob.status == JOB_STATUS_QUEUED)
        .order_by(IngestionJob.id.asc())
        .limit(limit)
    )
    return list(db.scalars(stmt))
