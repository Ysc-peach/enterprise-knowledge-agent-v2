"""Agent 问答接口（Phase 8）。

与 `/api/chat` 并存，不是替代关系：
  · `/api/chat`  = 纯 RAG（检索 → 生成），一步到位、便宜、可预测
  · `/api/agent/chat` = 多步决策（判定要不要检索 → 检索 → 判断够不够 → 可能再检索 → 生成）

保留两条路径是刻意的：**能直接把"Agent 比纯 RAG 强在哪、多花了多少 token"对比出来**。
如果只留一条，"该不该用 Agent"就永远是个说不清的问题。

同样的取舍在 `/agent/chat` 内部又来了一次 —— 两条：

  POST /chat          非流式，一次返回整段（统一信封 `{code, message, data}`）
  POST /chat/stream   流式（SSE），节点级进度 —— 见 `agent_service.stream_answer`

并存的理由同上：流式不是替代，是为了让"它为什么慢"能看见。Agent 的答案要跑
analyze / retrieve / evaluate / generate 好几步（可能好几轮），非流式时用户只能
盯着一个转圈猜测它在干什么；流式的价值是把**多步决策的进度**吐出来。

⚠️ 这里**刻意不逐字流答案**：README 早就定了口径 —— Agent 的价值在"多步决策的
进度"而不在"一个字一个字地蹦"。要逐字得给 generate 节点注入一条输出通道，
复杂度再上一档，留给后续。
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
from app.schemas.agent import AgentChatRequest, AgentChatResponse
from app.services import qa_gateway

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/agent", tags=["Agent"])
_web_channel = WebChannelAdapter()


@router.post(
    "/chat",
    response_model=ApiResponse[AgentChatResponse],
    summary="知识库 Agent 问答（多步决策，返回执行轨迹）",
)
def agent_chat(
    payload: AgentChatRequest,
    # 走 chat 那档配额：一次 Agent 问答会调 2~4 次大模型，比纯 RAG 更贵，
    # 所以它绝不能被排除在闸门之外。
    _: None = Depends(rate_limit("chat")),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    req = qa_gateway.QaRequest(
        query=payload.query,
        mode="agent",
        kb_ids=payload.kb_ids,
        top_k=payload.top_k,
        conversation_id=payload.conversation_id,
        channel=_web_channel.channel_name,
    )
    reply = qa_gateway.ask(db, current_user, req)
    return _web_channel.format_reply(reply)


@router.post("/chat/stream", summary="知识库 Agent 问答（SSE 流式，节点级进度）")
def agent_chat_stream(
    payload: AgentChatRequest,
    # 同样走 chat 那档配额（理由见上面的 /chat）
    _: None = Depends(rate_limit("chat")),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """流式 Agent 问答 —— 通过 `qa_gateway.stream` 统一过 FAQ 闸门再进入 Agent 流。"""
    req = qa_gateway.QaRequest(
        query=payload.query,
        mode="agent",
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
