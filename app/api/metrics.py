"""Prometheus 可观测性指标抓取端点（GET /api/metrics）。"""

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.config import settings
from app.core.exceptions import AppException
from app.core.observability import metrics_registry
from app.core.response import ErrorCode
from app.db.session import get_db
from app.models.ingestion_job import IngestionJob

router = APIRouter(tags=["监控指标"])


def _authorize_metrics(
    request: Request,
    db: Session = Depends(get_db),
    x_metrics_token: str | None = Header(default=None),
) -> None:
    if not settings.METRICS_ENABLED:
        raise AppException(ErrorCode.NOT_FOUND, "监控指标端点未启用")
    if settings.METRICS_PUBLIC:
        return
    if settings.METRICS_TOKEN and x_metrics_token == settings.METRICS_TOKEN:
        return

    # 默认走系统管理员 Bearer JWT 鉴权
    auth_header = request.headers.get("Authorization") or ""
    if auth_header.startswith("Bearer "):
        token = auth_header.removeprefix("Bearer ").strip()
        from fastapi.security import HTTPAuthorizationCredentials

        creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
        user = get_current_user(credentials=creds, db=db)
        if user.role.code == "admin":
            return
        raise AppException(ErrorCode.FORBIDDEN, "仅系统管理员可访问监控指标")

    raise AppException(ErrorCode.UNAUTHORIZED, "访问监控指标需要管理员凭据或 X-Metrics-Token")


@router.get(
    "/metrics",
    response_class=PlainTextResponse,
    summary="Prometheus 0.0.4 格式运行指标",
)
def prometheus_metrics(
    _: None = Depends(_authorize_metrics),
    db: Session = Depends(get_db),
):
    job_counts: dict[str, int] | None = None
    try:
        rows = db.execute(
            select(IngestionJob.status, func.count(IngestionJob.id)).group_by(IngestionJob.status)
        ).all()
        job_counts = {str(st): int(cnt) for st, cnt in rows}
    except Exception:  # noqa: BLE001
        job_counts = None

    body = metrics_registry.render_prometheus(job_counts=job_counts)
    return PlainTextResponse(
        content=body,
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )
