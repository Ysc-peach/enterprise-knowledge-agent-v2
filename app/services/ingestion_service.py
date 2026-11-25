"""持久化异步摄取/向量化任务调度与执行服务（Redis 队列 + DB 真相）。

执行模式由 `settings.WORKER_MODE` 控制：
  - `inline`（默认，本地单机零运维）：入库 `ingestion_jobs` 后交由 FastAPI `BackgroundTasks` 异步执行；
  - `redis`（生产独立 Worker）：入库 `ingestion_jobs` 后 `LPUSH` 到 Redis 队列，由独立 `python -m app.worker`
    进程 `BRPOP` 消费；若 Redis 不可达则自动记录告警并回退 `BackgroundTasks`，不阻塞上传。

无论哪种模式，所有任务状态、阶段进度、租约超时恢复与失败重试均落盘到 `ingestion_jobs` 表。
"""

import logging
import os
import socket
from datetime import datetime, timedelta, timezone

from fastapi import BackgroundTasks
from sqlalchemy.orm import Session

from app.config import settings
from app.core.exceptions import AppException
from app.core.response import ErrorCode
from app.db import session as db_session
from app.models.document import (
    STATUS_COMPLETED,
    STATUS_PENDING,
    VECTOR_STATUS_FAILED,
    VECTOR_STATUS_NONE,
    Document,
)
from app.models.ingestion_job import (
    JOB_STATUS_FAILED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    JOB_STATUS_SUCCEEDED,
    JOB_TYPE_INGEST,
    JOB_TYPE_VECTORIZE_DOC,
    JOB_TYPE_VECTORIZE_KB,
    IngestionJob,
)
from app.models.user import User
from app.repositories import document_repository, ingestion_job_repository
from app.services import knowledge_service

logger = logging.getLogger(__name__)

NO_JOB_ACCESS_MSG = "任务不存在或无权访问"


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def default_worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def _push_to_redis_queue(job_id: int) -> bool:
    try:
        from app.core.redis_client import get_redis

        client = get_redis()
        if client is None:
            return False
        client.lpush(settings.WORKER_QUEUE_KEY, str(job_id))
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("推送任务到 Redis 队列失败 job_id=%s err=%s", job_id, exc)
        return False


def enqueue_document_ingest(
    db: Session,
    *,
    doc: Document,
    created_by: int | None,
    auto_vectorize: bool | None = None,
) -> IngestionJob:
    """为文档创建一条待执行的 ingest 任务（已 commit）。"""
    use_auto_vec = settings.AUTO_VECTORIZE_ON_INGEST if auto_vectorize is None else bool(auto_vectorize)
    job = ingestion_job_repository.create(
        db,
        job_type=JOB_TYPE_INGEST,
        knowledge_base_id=doc.knowledge_base_id,
        document_id=doc.id,
        created_by=created_by,
        payload={"auto_vectorize": use_auto_vec},
        max_attempts=settings.WORKER_MAX_ATTEMPTS,
    )
    db.commit()
    return job


def enqueue_kb_vectorize(db: Session, *, user: User, kb_id: int) -> IngestionJob:
    """为知识库批量向量化创建一条持久化异步任务（已 commit）。"""
    knowledge_service.ensure_kb_permission(db, user, kb_id, knowledge_service.PERM_WRITE)
    docs = [
        d for d in document_repository.list_by_kb(db, kb_id)
        if d.status == STATUS_COMPLETED
    ]
    if not docs:
        raise AppException(ErrorCode.PARAM_ERROR, "该知识库下没有已处理完成的文档")

    job = ingestion_job_repository.create(
        db,
        job_type=JOB_TYPE_VECTORIZE_KB,
        knowledge_base_id=kb_id,
        document_id=None,
        created_by=user.id,
        payload={"doc_count": len(docs)},
        max_attempts=settings.WORKER_MAX_ATTEMPTS,
    )
    db.commit()
    return job


def dispatch_job(job_id: int, background_tasks: BackgroundTasks | None = None) -> str:
    """按 WORKER_MODE 投递任务。返回投递渠道：`redis` / `inline_bg` / `inline_sync`。"""
    mode = (settings.WORKER_MODE or "inline").strip().lower()
    if mode == "redis":
        if _push_to_redis_queue(job_id):
            logger.info("任务已投递至 Redis 队列 job_id=%s queue=%s", job_id, settings.WORKER_QUEUE_KEY)
            return "redis"
        logger.warning("WORKER_MODE=redis 但 Redis 不可用，降级为本地异步执行 job_id=%s", job_id)

    if background_tasks is not None:
        background_tasks.add_task(execute_job, job_id)
        return "inline_bg"

    execute_job(job_id)
    return "inline_sync"


def _mark_job_failed(db: Session, job_id: int, message: str) -> None:
    db.rollback()
    job = ingestion_job_repository.get_by_id(db, job_id)
    if job is None:
        return
    job.status = JOB_STATUS_FAILED
    job.stage = "failed"
    job.error_msg = message
    job.lease_expires_at = None
    job.finished_at = _utcnow_naive()
    db.commit()


def execute_job(job_id: int, *, worker_id: str | None = None) -> None:
    """执行单条任务（可在 BackgroundTasks 或独立 Worker 进程中调用）。"""
    wid = worker_id or default_worker_id()
    now = _utcnow_naive()

    with db_session.new_session() as db:
        job = ingestion_job_repository.get_by_id(db, job_id)
        if job is None:
            logger.warning("任务不存在，跳过执行 job_id=%s", job_id)
            return
        if job.status == JOB_STATUS_SUCCEEDED:
            return
        if (
            job.status == JOB_STATUS_RUNNING
            and job.lease_expires_at is not None
            and job.lease_expires_at > now
        ):
            logger.info("任务正由其他 worker 持有租约，跳过 job_id=%s worker=%s", job_id, job.worker_id)
            return

        job.status = JOB_STATUS_RUNNING
        job.stage = "starting"
        job.progress = 5
        job.attempts += 1
        job.worker_id = wid
        job.started_at = now
        job.finished_at = None
        job.error_msg = None
        job.lease_expires_at = now + timedelta(seconds=settings.WORKER_LEASE_SECONDS)
        db.commit()

        job_type = job.job_type
        doc_id = job.document_id
        kb_id = job.knowledge_base_id
        payload = dict(job.payload or {})

    # 业务执行阶段（可能较耗时），结束后回写结果
    try:
        if job_type == JOB_TYPE_INGEST:
            if doc_id is None:
                raise AppException(ErrorCode.PARAM_ERROR, "摄取任务缺少 document_id")
            _run_ingest_job(job_id, doc_id, auto_vectorize=bool(payload.get("auto_vectorize", False)))
        elif job_type == JOB_TYPE_VECTORIZE_DOC:
            if doc_id is None:
                raise AppException(ErrorCode.PARAM_ERROR, "向量化任务缺少 document_id")
            _run_vectorize_doc_job(job_id, doc_id)
        elif job_type == JOB_TYPE_VECTORIZE_KB:
            _run_vectorize_kb_job(job_id, kb_id)
        else:
            raise AppException(ErrorCode.PARAM_ERROR, f"未知的任务类型：{job_type}")
    except AppException as exc:
        logger.warning("任务执行失败 job_id=%s type=%s msg=%s", job_id, job_type, exc.message)
        with db_session.new_session() as db:
            _mark_job_failed(db, job_id, exc.message)
    except Exception:
        logger.exception("任务执行出现未预期异常 job_id=%s type=%s", job_id, job_type)
        with db_session.new_session() as db:
            _mark_job_failed(db, job_id, "任务执行失败，请查看服务端日志")


def _update_job_progress(job_id: int, *, stage: str, progress: int) -> None:
    with db_session.new_session() as db:
        job = ingestion_job_repository.get_by_id(db, job_id)
        if job is None:
            return
        job.stage = stage
        job.progress = max(0, min(100, progress))
        job.lease_expires_at = _utcnow_naive() + timedelta(seconds=settings.WORKER_LEASE_SECONDS)
        db.commit()


def _finish_job(job_id: int, *, result: dict) -> None:
    with db_session.new_session() as db:
        job = ingestion_job_repository.get_by_id(db, job_id)
        if job is None:
            return
        job.status = JOB_STATUS_SUCCEEDED
        job.stage = "done"
        job.progress = 100
        job.result = result
        job.error_msg = None
        job.lease_expires_at = None
        job.finished_at = _utcnow_naive()
        db.commit()


def _run_ingest_job(job_id: int, doc_id: int, *, auto_vectorize: bool) -> None:
    from app.services import document_service, vector_service

    _update_job_progress(job_id, stage="parsing", progress=20)
    document_service.process_document(doc_id)

    with db_session.new_session() as db:
        doc = document_repository.get_by_id(db, doc_id)
        if doc is None:
            raise AppException(ErrorCode.NOT_FOUND, "文档不存在或已被删除")
        if doc.status != STATUS_COMPLETED:
            raise AppException(ErrorCode.FILE_ERROR, doc.error_msg or "文档解析失败")
        chunk_count = doc.chunk_count
        char_count = doc.char_count

    result: dict = {
        "document_id": doc_id,
        "chunk_count": chunk_count,
        "char_count": char_count,
        "vector_status": VECTOR_STATUS_NONE,
    }

    if auto_vectorize:
        _update_job_progress(job_id, stage="vectorizing", progress=75)
        try:
            with db_session.new_session() as db:
                doc = document_repository.get_by_id(db, doc_id)
                if doc is not None:
                    vec = vector_service.vectorize_document_internal(db, doc, do_flush=True)
                    result["vectorized"] = vec["vectorized"]
                    result["flushed"] = vec["flushed"]
                    result["vector_status"] = doc.vector_status
        except AppException as exc:
            # 向量化失败不推翻文档文本解析成功：文档仍可按关键词路被检索，管理员可单独重试向量化
            logger.warning(
                "自动向量化失败（文档解析已完成）job_id=%s doc_id=%s err=%s",
                job_id, doc_id, exc.message,
            )
            result["vector_status"] = VECTOR_STATUS_FAILED
            result["vector_error"] = exc.message
        except Exception:
            logger.exception("自动向量化出现未预期异常 job_id=%s doc_id=%s", job_id, doc_id)
            result["vector_status"] = VECTOR_STATUS_FAILED
            result["vector_error"] = "自动向量化失败，请稍后手动重试"

    _finish_job(job_id, result=result)


def _run_vectorize_doc_job(job_id: int, doc_id: int) -> None:
    from app.services import vector_service

    _update_job_progress(job_id, stage="vectorizing", progress=30)
    with db_session.new_session() as db:
        doc = document_repository.get_by_id(db, doc_id)
        if doc is None:
            raise AppException(ErrorCode.NOT_FOUND, "文档不存在或已被删除")
        vec = vector_service.vectorize_document_internal(db, doc, do_flush=True)
    _finish_job(job_id, result=vec)


def _run_vectorize_kb_job(job_id: int, kb_id: int) -> None:
    from app.rag import vector_store
    from app.services import vector_service

    with db_session.new_session() as db:
        docs = [
            d for d in document_repository.list_by_kb(db, kb_id)
            if d.status == STATUS_COMPLETED
        ]
        doc_ids = [d.id for d in docs]

    if not doc_ids:
        raise AppException(ErrorCode.PARAM_ERROR, "该知识库下没有已处理完成的文档")

    _update_job_progress(job_id, stage="vectorizing", progress=10)
    written = 0
    succeeded_docs = 0
    failed_docs: list[dict] = []
    total = len(doc_ids)

    for idx, doc_id in enumerate(doc_ids, start=1):
        with db_session.new_session() as db:
            doc = document_repository.get_by_id(db, doc_id)
            if doc is None or doc.status != STATUS_COMPLETED:
                continue
            try:
                res = vector_service.vectorize_document_internal(db, doc, do_flush=False)
                written += res["vectorized"]
                succeeded_docs += 1
            except AppException as exc:
                failed_docs.append({"document_id": doc_id, "error": exc.message})
        pct = 10 + int(85 * idx / total)
        _update_job_progress(job_id, stage="vectorizing", progress=pct)

    flushed = vector_store.flush() if written else True
    result = {
        "collection": settings.MILVUS_COLLECTION,
        "documents": succeeded_docs,
        "failed_documents": failed_docs,
        "vectorized": written,
        "flushed": flushed,
    }
    if succeeded_docs == 0 and failed_docs:
        raise AppException(ErrorCode.MILVUS_ERROR, failed_docs[0]["error"])
    _finish_job(job_id, result=result)


def recover_stale_jobs() -> list[int]:
    """回收租约超时的 running 任务：未超重试上限则重新入队，否则标 failed。"""
    now = _utcnow_naive()
    requeued: list[int] = []
    with db_session.new_session() as db:
        stale = ingestion_job_repository.find_stale_running(db, now=now)
        for job in stale:
            if job.attempts < job.max_attempts:
                job.status = JOB_STATUS_QUEUED
                job.stage = "queued"
                job.lease_expires_at = None
                job.error_msg = "上次执行超时，系统已自动重新入队"
                requeued.append(job.id)
            else:
                job.status = JOB_STATUS_FAILED
                job.stage = "failed"
                job.lease_expires_at = None
                job.finished_at = now
                job.error_msg = "任务执行超时且已达最大重试次数"
        if stale:
            db.commit()

    if (settings.WORKER_MODE or "inline").strip().lower() == "redis":
        for jid in requeued:
            _push_to_redis_queue(jid)
    if requeued:
        logger.warning("已回收并重投超时任务 job_ids=%s", requeued)
    return requeued


# ==================== 查询与重试（带权限校验） ====================


def list_jobs(
    db: Session,
    user: User,
    *,
    kb_id: int | None = None,
    status: str | None = None,
    document_id: int | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[IngestionJob], dict[str, int]]:
    if kb_id is not None:
        knowledge_service.ensure_kb_permission(db, user, kb_id, knowledge_service.PERM_READ)
        scope: list[int] | None = [kb_id]
    else:
        scope = knowledge_service.get_accessible_kb_ids(db, user)

    items = ingestion_job_repository.list_jobs(
        db, kb_ids=scope, status=status, document_id=document_id, limit=limit, offset=offset
    )
    counts = ingestion_job_repository.count_by_status(db, kb_ids=scope)
    return items, counts


def get_job(db: Session, user: User, job_id: int) -> IngestionJob:
    job = ingestion_job_repository.get_by_id(db, job_id)
    if job is None:
        raise AppException(ErrorCode.NOT_FOUND, NO_JOB_ACCESS_MSG)
    try:
        knowledge_service.ensure_kb_permission(
            db, user, job.knowledge_base_id, knowledge_service.PERM_READ
        )
    except AppException:
        raise AppException(ErrorCode.NOT_FOUND, NO_JOB_ACCESS_MSG)
    return job


def retry_job(
    db: Session,
    user: User,
    job_id: int,
    background_tasks: BackgroundTasks | None = None,
) -> IngestionJob:
    """重试失败或卡住的任务（需要对该知识库有 write 权限）。"""
    job = ingestion_job_repository.get_by_id(db, job_id)
    if job is None:
        raise AppException(ErrorCode.NOT_FOUND, NO_JOB_ACCESS_MSG)
    try:
        knowledge_service.ensure_kb_permission(
            db, user, job.knowledge_base_id, knowledge_service.PERM_WRITE
        )
    except AppException:
        raise AppException(ErrorCode.NOT_FOUND, NO_JOB_ACCESS_MSG)

    if job.status == JOB_STATUS_RUNNING:
        now = _utcnow_naive()
        if job.lease_expires_at is None or job.lease_expires_at > now:
            raise AppException(ErrorCode.CONFLICT, "任务正在执行中，请勿重复重试")

    job.status = JOB_STATUS_QUEUED
    job.stage = "queued"
    job.progress = 0
    job.error_msg = None
    job.lease_expires_at = None
    job.finished_at = None

    if job.job_type == JOB_TYPE_INGEST and job.document_id is not None:
        doc = document_repository.get_by_id(db, job.document_id)
        if doc is not None:
            doc.status = STATUS_PENDING
            doc.error_msg = None

    db.commit()
    dispatch_job(job.id, background_tasks=background_tasks)
    return job
