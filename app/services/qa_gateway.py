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
import logging
import time
from typing import Any, Iterator, Literal

from sqlalchemy.orm import Session

from app.channels.base import ChannelReply
from app.db import session as db_session
from app.models.user import User
from app.services import agent_service, faq_service, rag_service, telemetry_service

logger = logging.getLogger(__name__)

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
    """同步问答统一入口（FAQ 闸门 -> RAG / Agent），并统一采集无正文遥测与监控指标。"""
    faq_data = faq_service.answer_from_faq(
        db,
        user,
        query=req.query,
        kb_ids=req.kb_ids,
        conversation_id=req.conversation_id,
    )
    if faq_data is not None:
        telemetry_service.record_qa_event(
            db, user_id=user.id, channel=req.channel, mode="faq", data=faq_data
        )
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
        telemetry_service.record_qa_event(
            db, user_id=user.id, channel=req.channel, mode="agent", data=data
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
    telemetry_service.record_qa_event(
        db, user_id=user.id, channel=req.channel, mode="rag", data=data
    )
    msg = "ok" if data["hit"] else "未检索到相关资料，未调用大模型"
    return ChannelReply(data=data, message=msg, from_faq=False)


def _wrap_stream_with_telemetry(
    *,
    user_id: int,
    channel: str,
    mode: str,
    events: Iterator[dict[str, Any]],
) -> Iterator[dict[str, Any]]:
    """透传 SSE 事件字典流，顺手采集首字延迟（TTFT）与终帧遥测指标。

    ⚠️ 严禁复用请求级 `db`（SSE 响应体开始迭代时路由依赖已关闭原 session），
    终帧落遥测必须使用短生命周期 `db_session.new_session()`。
    """
    started = time.perf_counter()
    ttft_ms: int | None = None
    for ev in events:
        if isinstance(ev, dict):
            ev_name = ev.get("event")
            ev_data = ev.get("data")
            if ev_name == "delta" and ttft_ms is None:
                ttft_ms = int((time.perf_counter() - started) * 1000)
            elif ev_name == "done" and isinstance(ev_data, dict):
                try:
                    with db_session.new_session() as tele_db:
                        telemetry_service.record_qa_event(
                            tele_db,
                            user_id=user_id,
                            channel=channel,
                            mode=mode,
                            data=ev_data,
                            ttft_ms=ttft_ms,
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("流式终帧写入 qa_telemetry 失败（不影响流式返回）：%s", exc)
        yield ev


def stream(
    db: Session, user: User, req: QaRequest
) -> tuple[ChannelReply | None, Iterator[dict[str, Any]] | None]:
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
        telemetry_service.record_qa_event(
            db, user_id=user.id, channel=req.channel, mode="faq", data=faq_data
        )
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
        return None, _wrap_stream_with_telemetry(
            user_id=user.id, channel=req.channel, mode="agent", events=events
        )

    events = rag_service.stream_answer(
        db,
        user,
        query=req.query,
        kb_ids=req.kb_ids,
        top_k=req.top_k,
        conversation_id=req.conversation_id,
    )
    return None, _wrap_stream_with_telemetry(
        user_id=user.id, channel=req.channel, mode="rag", events=events
    )
