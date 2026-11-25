"""多轮指代消解 / Query 改写器（纯 RAG 与 Agent 共用）。

只在 `settings.RAG_QUERY_REWRITE_ENABLED=True` 且 `history` 非空时触发：
  - 将省略主语或含指代词的追问（如“那病假呢？”“如果超过 5 天怎么审批？”）改写为
    可独立检索的完整问句；
  - 若用户切换了全新话题（如上一轮问年假，本轮问“差旅住宿费上限是多少”），
    保持原句不改写，避免历史话题污染新检索；
  - 上游失败时自动降级返回原问句，绝不阻断问答主链路。
"""

import logging

from app.agent.schemas import parse_rewrite_decision
from app.config import settings
from app.rag import llm

logger = logging.getLogger(__name__)

REWRITE_SYSTEM = """你是企业知识库检索查询改写器。根据最近几轮对话历史，判断「当前问题」是否依赖上文（例如省略主语、使用代词"它/这个/那/上述"、或延续上一话题追问条件）。

规则：
1. 若当前问题依赖上文，请将其补全为一个**语义完整、可独立用于检索的简短中文问句**。
2. 若当前问题本身已经完整、或已经切换到全新话题，**不要拼接旧话题词**，直接原样保留。
3. 严禁编造对话中未出现过的制度规定或数字。
4. 仅输出 JSON，格式严格为：
{"needs_rewrite": true或false, "standalone_query": "改写后的独立问句或原问句"}"""

# 最多带最近 3 轮（6 条消息）做指代消解，避免长历史浪费 token
_MAX_REWRITE_HISTORY_MESSAGES = 6


def _format_rewrite_user(query: str, history: list[tuple[str, str]]) -> str:
    recent = history[-_MAX_REWRITE_HISTORY_MESSAGES:]
    lines = []
    for role, text in recent:
        label = "用户" if role == "user" else "助手"
        snippet = " ".join((text or "").split())[:240]
        lines.append(f"{label}：{snippet}")
    return "对话历史：\n" + "\n".join(lines) + f"\n\n当前问题：{query}"


def rewrite_query(
    query: str,
    history: list[tuple[str, str]] | None,
) -> tuple[str, bool, dict]:
    """返回 `(检索用查询词, 是否发生了改写, usage_dict)`。"""
    if not settings.RAG_QUERY_REWRITE_ENABLED or not history:
        return query, False, {}

    try:
        out = llm.chat(
            REWRITE_SYSTEM,
            _format_rewrite_user(query, history),
            max_tokens=160,
            temperature=0,
        )
        decision = parse_rewrite_decision(out.get("answer") or "", original_query=query)
        usage = out.get("usage") or {}
        if decision.needs_rewrite:
            logger.info("多轮 Query 改写 %r -> %r", query[:60], decision.standalone_query[:80])
            return decision.standalone_query, True, usage
        return query, False, usage
    except Exception as exc:  # noqa: BLE001
        logger.warning("多轮 Query 改写失败，降级使用原问句：%s", str(exc)[:200])
        return query, False, {}
