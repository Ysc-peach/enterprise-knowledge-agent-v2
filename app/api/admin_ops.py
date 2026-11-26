"""管理员质量运营（Bad Case 飞轮）与全公司运营看板接口（仅系统管理员）。"""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.core.response import ApiResponse, success
from app.db.session import get_db
from app.models.message_feedback import RATING_DOWN
from app.models.user import User
from app.schemas.admin_ops import (
    AdminAnalyticsOverviewOut,
    AdminFeedbackListOut,
    AdminFeedbackToFaqRequest,
    AdminFeedbackUpdate,
    EvalExportOut,
)
from app.services import feedback_ops_service, telemetry_service

router = APIRouter(prefix="/admin", tags=["运营与质量"])


@router.get(
    "/feedbacks",
    response_model=ApiResponse[AdminFeedbackListOut],
    summary="Bad Case / 答案反馈运营列表（仅系统管理员）",
)
def list_feedbacks(
    rating: str | None = Query(default=RATING_DOWN, description="评分过滤：down / up / 留空看全部"),
    status: str | None = Query(default=None, description="处置状态过滤"),
    reason: str | None = Query(default=None, description="差评原因过滤"),
    kb_id: int | None = Query(default=None, ge=1, description="按关联知识库过滤"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    data = feedback_ops_service.list_admin_feedbacks(
        db,
        rating=rating or None,
        status=status or None,
        reason=reason or None,
        kb_id=kb_id,
        limit=limit,
        offset=offset,
    )
    return success(data)


@router.get(
    "/feedbacks/export-eval",
    response_model=ApiResponse[EvalExportOut],
    summary="一键将差评导出为标准评测用例 JSON",
)
def export_eval(
    status: str | None = Query(default=None, description="只导出指定状态的差评"),
    reason: str | None = Query(default=None, description="只导出指定原因的差评"),
    mark_exported: bool = Query(default=False, description="是否将导出中的 open 差评标记为 exported_eval"),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    data = feedback_ops_service.export_feedbacks_as_eval(
        db, admin, status=status or None, reason=reason or None, mark_exported=mark_exported
    )
    return success(data)


@router.patch(
    "/feedbacks/{feedback_id}",
    summary="更新差评处置状态与备注",
)
def update_feedback(
    feedback_id: int,
    payload: AdminFeedbackUpdate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    fb = feedback_ops_service.update_feedback_status(
        db,
        admin,
        feedback_id,
        status=payload.status,
        resolution_note=payload.resolution_note,
    )
    return success(
        {
            "id": fb.id,
            "status": fb.status,
            "handled_by": fb.handled_by,
            "handled_at": fb.handled_at.isoformat() if fb.handled_at else None,
            "resolution_note": fb.resolution_note,
            "linked_faq_id": fb.linked_faq_id,
        },
        "处置状态已更新",
    )


@router.post(
    "/feedbacks/{feedback_id}/to-faq",
    summary="一键将差评转为知识库 FAQ 标准答案",
)
def feedback_to_faq(
    feedback_id: int,
    payload: AdminFeedbackToFaqRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    data = feedback_ops_service.convert_feedback_to_faq(db, admin, feedback_id, payload)
    return success(data, "已转为知识库 FAQ 并关闭该条差评")


@router.get(
    "/analytics/overview",
    response_model=ApiResponse[AdminAnalyticsOverviewOut],
    summary="全公司运营趋势、命中率与 Token 费用看板（仅系统管理员）",
)
def analytics_overview(
    days: int = Query(default=7, ge=1, le=90, description="统计天数（1-90）"),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    data = telemetry_service.get_admin_analytics_overview(db, days=days)
    return success(data)
