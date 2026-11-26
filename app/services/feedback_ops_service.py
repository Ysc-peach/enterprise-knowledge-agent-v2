"""管理员 Bad Case 运营工作台服务层（差评排查、状态流转、一键转 FAQ、导出评测集 JSON）。"""

from datetime import datetime
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import AppException
from app.core.response import ErrorCode
from app.models.message import ROLE_USER, Message
from app.models.message_feedback import (
    ALL_STATUSES,
    RATING_DOWN,
    STATUS_EXPORTED_EVAL,
    STATUS_RESOLVED_FAQ,
    MessageFeedback,
)
from app.models.user import User
from app.schemas.admin_ops import AdminFeedbackToFaqRequest
from app.schemas.faq import FaqOut
from app.services import faq_service

logger = logging.getLogger(__name__)


def _infer_kb_ids(msg: Message) -> list[int]:
    ids: list[int] = []
    seen: set[int] = set()
    for s in msg.sources or []:
        if isinstance(s, dict) and s.get("knowledge_base_id") is not None:
            k = int(s["knowledge_base_id"])
            if k not in seen:
                seen.add(k)
                ids.append(k)
    meta = msg.meta or {}
    if isinstance(meta, dict):
        if meta.get("faq_kb_id") is not None:
            k = int(meta["faq_kb_id"])
            if k not in seen:
                seen.add(k)
                ids.append(k)
        for k in meta.get("searched_kb_ids") or []:
            if isinstance(k, int) and k not in seen:
                seen.add(k)
                ids.append(k)
    return ids


def _load_preceding_questions(db: Session, assistant_msgs: list[Message]) -> dict[int, str]:
    """为一批 assistant 消息批量回查同一会话中紧邻的前一条 user 提问，避免 N+1。"""
    if not assistant_msgs:
        return {}
    conv_ids = sorted({m.conversation_id for m in assistant_msgs})
    user_msgs = list(
        db.scalars(
            select(Message)
            .where(Message.conversation_id.in_(conv_ids), Message.role == ROLE_USER)
            .order_by(Message.conversation_id, Message.id)
        )
    )
    by_conv: dict[int, list[Message]] = {}
    for um in user_msgs:
        by_conv.setdefault(um.conversation_id, []).append(um)

    result: dict[int, str] = {}
    for am in assistant_msgs:
        candidates = by_conv.get(am.conversation_id) or []
        chosen = ""
        for um in candidates:
            if um.id < am.id:
                chosen = um.content
            else:
                break
        result[am.id] = chosen
    return result


def list_admin_feedbacks(
    db: Session,
    *,
    rating: str | None = RATING_DOWN,
    status: str | None = None,
    reason: str | None = None,
    kb_id: int | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    stmt = (
        select(MessageFeedback, Message, User)
        .join(Message, Message.id == MessageFeedback.message_id)
        .join(User, User.id == MessageFeedback.user_id)
        .order_by(MessageFeedback.updated_at.desc(), MessageFeedback.id.desc())
    )
    if rating:
        stmt = stmt.where(MessageFeedback.rating == rating)
    if status:
        stmt = stmt.where(MessageFeedback.status == status)
    if reason:
        stmt = stmt.where(MessageFeedback.reason == reason)

    rows = list(db.execute(stmt).all())
    # 若按 kb_id 过滤，基于消息来源/检索范围的 kb_ids 精确筛选
    filtered: list[tuple[MessageFeedback, Message, User, list[int]]] = []
    for fb, msg, user in rows:
        kb_ids = _infer_kb_ids(msg)
        if kb_id is not None and kb_id not in kb_ids:
            continue
        filtered.append((fb, msg, user, kb_ids))

    total = len(filtered)
    page = filtered[offset : offset + limit]
    q_map = _load_preceding_questions(db, [msg for _, msg, _, _ in page])

    items: list[dict[str, Any]] = []
    for fb, msg, user, kb_ids in page:
        meta = msg.meta if isinstance(msg.meta, dict) else {}
        items.append(
            {
                "id": fb.id,
                "message_id": fb.message_id,
                "conversation_id": msg.conversation_id,
                "user_id": fb.user_id,
                "username": user.username,
                "rating": fb.rating,
                "reason": fb.reason,
                "comment": fb.comment,
                "status": fb.status,
                "handled_by": fb.handled_by,
                "handled_at": fb.handled_at,
                "resolution_note": fb.resolution_note,
                "linked_faq_id": fb.linked_faq_id,
                "question": q_map.get(msg.id, ""),
                "answer": msg.content or "",
                "answer_mode": meta.get("answer_mode"),
                "kb_ids": kb_ids,
                "sources": list(msg.sources or []),
                "created_at": fb.created_at,
                "updated_at": fb.updated_at,
            }
        )
    return {"items": items, "total": total}


def update_feedback_status(
    db: Session,
    admin: User,
    feedback_id: int,
    *,
    status: str,
    resolution_note: str | None = None,
) -> MessageFeedback:
    if status not in ALL_STATUSES:
        raise AppException(ErrorCode.PARAM_ERROR, f"非法处置状态：{status}")
    fb = db.get(MessageFeedback, feedback_id)
    if fb is None:
        raise AppException(ErrorCode.NOT_FOUND, "反馈记录不存在")
    fb.status = status
    fb.handled_by = admin.id
    fb.handled_at = datetime.now()
    if resolution_note is not None:
        fb.resolution_note = resolution_note.strip() or None
    db.commit()
    db.refresh(fb)
    return fb


def convert_feedback_to_faq(
    db: Session,
    admin: User,
    feedback_id: int,
    payload: AdminFeedbackToFaqRequest,
) -> dict[str, Any]:
    fb = db.get(MessageFeedback, feedback_id)
    if fb is None:
        raise AppException(ErrorCode.NOT_FOUND, "反馈记录不存在")

    faq = faq_service.create_faq(
        db,
        admin,
        kb_id=payload.knowledge_base_id,
        question=payload.question,
        answer=payload.answer,
        sort_order=payload.sort_order,
        aliases=payload.aliases,
    )
    fb.status = STATUS_RESOLVED_FAQ
    fb.linked_faq_id = faq.id
    fb.handled_by = admin.id
    fb.handled_at = datetime.now()
    if payload.resolution_note is not None:
        fb.resolution_note = payload.resolution_note.strip() or None
    elif not fb.resolution_note:
        fb.resolution_note = f"已转为 FAQ #{faq.id}"
    db.commit()
    db.refresh(fb)
    return {
        "feedback_id": fb.id,
        "status": fb.status,
        "linked_faq_id": fb.linked_faq_id,
        "faq": FaqOut.model_validate(faq).model_dump(mode="json"),
    }


def export_feedbacks_as_eval(
    db: Session,
    admin: User,
    *,
    status: str | None = None,
    reason: str | None = None,
    mark_exported: bool = False,
) -> dict[str, Any]:
    """将差评导出为标准评测用例 JSON（可直接并入 evaluation/datasets/）。"""
    bundle = list_admin_feedbacks(
        db,
        rating=RATING_DOWN,
        status=status,
        reason=reason,
        limit=500,
        offset=0,
    )
    cases: list[dict[str, Any]] = []
    exported_ids: list[int] = []
    for item in bundle["items"]:
        if not item["question"]:
            continue
        doc_names = []
        for s in item["sources"]:
            if isinstance(s, dict) and s.get("document_name"):
                name = str(s["document_name"])
                if name not in doc_names:
                    doc_names.append(name)
        cases.append(
            {
                "id": f"fb_{item['id']}",
                "category": item["reason"] or "bad_case",
                "query": item["question"],
                "expected_doc_keywords": doc_names[:3],
                "expected_quotes": [],
                "source_feedback_id": item["id"],
                "reason": item["reason"],
                "comment": item["comment"],
                "bad_answer_preview": (item["answer"] or "")[:240],
            }
        )
        exported_ids.append(item["id"])

    if mark_exported and exported_ids:
        now = datetime.now()
        for fb in db.scalars(
            select(MessageFeedback).where(MessageFeedback.id.in_(exported_ids))
        ):
            if fb.status == "open":
                fb.status = STATUS_EXPORTED_EVAL
                fb.handled_by = admin.id
                fb.handled_at = now
        db.commit()

    return {
        "exported_at": datetime.now(),
        "count": len(cases),
        "cases": cases,
    }
