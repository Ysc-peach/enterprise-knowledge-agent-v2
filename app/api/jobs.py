"""后台异步任务接口（摄取与批量向量化任务观测与重试）。"""

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.response import ApiResponse, success
from app.db.session import get_db
from app.models.user import User
from app.schemas.job import IngestionJobListOut, IngestionJobOut
from app.services import ingestion_service

router = APIRouter(prefix="/jobs", tags=["后台任务"])


def _job_out(job) -> dict:
    return IngestionJobOut.model_validate(job).model_dump(mode="json")


@router.get(
    "",
    response_model=ApiResponse[IngestionJobListOut],
    summary="查看后台摄取与向量化任务列表",
)
def list_jobs(
    kb_id: int | None = Query(default=None, description="按知识库过滤"),
    status: str | None = Query(default=None, description="按状态过滤：queued / running / succeeded / failed"),
    document_id: int | None = Query(default=None, description="按文档过滤"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    items, counts = ingestion_service.list_jobs(
        db, current_user, kb_id=kb_id, status=status, document_id=document_id, limit=limit, offset=offset
    )
    return success({"items": [_job_out(j) for j in items], "counts": counts})


@router.get(
    "/{job_id}",
    response_model=ApiResponse[IngestionJobOut],
    summary="查看单条后台任务详情与进度",
)
def get_job(
    job_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    job = ingestion_service.get_job(db, current_user, job_id)
    return success(_job_out(job))


@router.post(
    "/{job_id}/retry",
    response_model=ApiResponse[IngestionJobOut],
    summary="重试失败或超时的后台任务（需对该知识库有 write 权限）",
)
def retry_job(
    job_id: int,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    job = ingestion_service.retry_job(db, current_user, job_id, background_tasks=background_tasks)
    return success(_job_out(job), "任务已重新入队")
