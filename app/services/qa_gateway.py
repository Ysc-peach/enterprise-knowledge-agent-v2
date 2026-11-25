"""统一问答入口网关（QaGateway）。

职责：
  把原先散落在 `/api/chat`、`/api/chat/stream`、`/api/agent/chat`、`/api/agent/chat/stream`
  四处的 FAQ 闸门与 RAG / Agent 路由收口到同一层，并作为未来 IM 渠道（企微/飞书/钉钉）
  复用的唯一业务入口。

执行顺序（不可颠倒）：
  1. FAQ 精确匹配闸门（命中即直接返回标准答案，不检索、不调 LLM，流式也退回 JSON 信封）；
  2. 按 `mode` 分发到 `rag_service` 或 `agent_service`（同步或 SSE 事件流）。
"""

from dataclasses import dataclass
from typing import Any, Iterator, Literal

from sqlalchemy.orm import Session

from app.channels.base import ChannelReply
from app.models.user import User
from app.services import agent_service, faq_service, rag_service

QaMode = Literal["rag", "agent"]

FAQ_HIT_MESSAGE = "来自常见问题（标准答案，未调用大模型）"


@dataclass(frozen=True)
class QaRequest:
    """渠道无关的问答请求。"""

    query: str
    mode: QaMode = "rag"
    kb_ids: list[int] | None = None
    top_k: int = 5
    conversation_id: int | None = None
    channel: str = "web"


def ask(db: Session, user: User, req: QaRequest) -> ChannelReply:
    """同步问答统一入口（FAQ 闸门 -> RAG / Agent）。"""
    faq_data = faq_service.answer_from_faq(
        db,
        user,
        query=req.query,
        kb_ids=req.kb_ids,
        conversation_id=req.conversation_id,
    )
    if faq_data is not None:
        return ChannelReply(data=faq_data, message=FAQ_HIT_MESSAGE, from_faq=True)

    if req.mode == "agent":
        data = agent_service.answer(
            db,
            user,
            query=req.query,
            kb_ids=req.kb_ids,
            top_k=req.top_k,
            conversation_id=req.conversation_id,
        )
        msg = "已获取资料" if data["hit"] else "未使用知识库资料"
        return ChannelReply(data=data, message=msg, from_faq=False)

    data = rag_service.answer(
        db,
        user,
        query=req.query,
        kb_ids=req.kb_ids,
        top_k=req.top_k,
        conversation_id=req.conversation_id,
    )
    msg = "ok" if data["hit"] else "未检索到相关资料，未调用大模型"
    return ChannelReply(data=data, message=msg, from_faq=False)


def stream(
    db: Session, user: User, req: QaRequest
) -> tuple[ChannelReply | None, Iterator[tuple[str, dict[str, Any]]] | None]:
    """流式问答统一入口。

    返回 `(faq_reply, events)` 二选一：
      - 若命中 FAQ：返回 `(ChannelReply, None)`，调用方直接返回 JSON 信封，不开 SSE 流；
      - 否则：先同步跑完 prepare（确保越权/配额/上游失败在响应开始前抛出标准 HTTP 异常），
        返回 `(None, events_iterator)`。
    """
    faq_data = faq_service.answer_from_faq(
        db,
        user,
        query=req.query,
        kb_ids=req.kb_ids,
        conversation_id=req.conversation_id,
    )
    if faq_data is not None:
        return ChannelReply(data=faq_data, message=FAQ_HIT_MESSAGE, from_faq=True), None

    if req.mode == "agent":
        events = agent_service.stream_answer(
            db,
            user,
            query=req.query,
            kb_ids=req.kb_ids,
            top_k=req.top_k,
            conversation_id=req.conversation_id,
        )
        return None, events

    events = rag_service.stream_answer(
        db,
        user,
        query=req.query,
        kb_ids=req.kb_ids,
        top_k=req.top_k,
        conversation_id=req.conversation_id,
    )
    return None, events
