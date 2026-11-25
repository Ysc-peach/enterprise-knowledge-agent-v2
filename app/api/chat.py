"""RAG 问答接口。

Phase 6 的出口：问题进、答案 + 引用出。
检索环节直接复用 `vector_service.search()`，与 `/api/search` 走**同一条路径**。

两个端点**并存**（不是用一个开关去切）：

  POST /chat          非流式，一次返回整段（统一信封 `{code, message, data}`）
  POST /chat/stream   流式（SSE），逐字返回

并存的理由与 `/api/chat` vs `/api/agent/chat` 一样：能直接对比两条路的行为，
现有调用方与测试也一行不用改。两条路共用 `rag_service._prepare()`，
所以"检索到哪些资料、要不要调模型"的判断**只有一份**。
"""

import logging

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, rate_limit
from app.api.sse import SSE_HEADERS, iter_sse
from app.channels import WebChannelAdapter
from app.core.response import ApiResponse
from app.db.session import get_db
from app.models.user import User
from app.schemas.chat import ChatRequest, ChatResponse
from app.services import qa_gateway

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/chat", tags=["问答"])
_web_channel = WebChannelAdapter()


@router.post(
    "",
    response_model=ApiResponse[ChatResponse],
    summary="知识库问答（RAG，答案带引用来源）",
)
def chat(
    payload: ChatRequest,
    # 限流放最前面：它比后续的检索/生成便宜得多，应当最先拦。
    # 配额是最紧的一档 —— 一次问答要打 rerank + LLM 两个付费上游。
    _: None = Depends(rate_limit("chat")),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    req = qa_gateway.QaRequest(
        query=payload.query,
        mode="rag",
        kb_ids=payload.kb_ids,
        top_k=payload.top_k,
        conversation_id=payload.conversation_id,
        channel=_web_channel.channel_name,
    )
    reply = qa_gateway.ask(db, current_user, req)
    return _web_channel.format_reply(reply)


@router.post("/stream", summary="知识库问答（SSE 流式，逐字返回）")
def chat_stream(
    payload: ChatRequest,
    _: None = Depends(rate_limit("chat")),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """流式问答 —— 通过 `qa_gateway.stream` 统一过 FAQ 闸门再进入 RAG 流。"""
    req = qa_gateway.QaRequest(
        query=payload.query,
        mode="rag",
        kb_ids=payload.kb_ids,
        top_k=payload.top_k,
        conversation_id=payload.conversation_id,
        channel=_web_channel.channel_name,
    )
    faq_reply, events = qa_gateway.stream(db, current_user, req)
    if faq_reply is not None:
        return _web_channel.format_reply(faq_reply)

    return StreamingResponse(
        iter_sse(events), media_type="text/event-stream", headers=SSE_HEADERS
    )
