"""RAG 问答的请求 / 响应模型。"""

from typing import Literal

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    query: str = Field(min_length=1, max_length=1000, description="用户问题")
    kb_ids: list[int] | None = Field(
        default=None,
        description="限定在这些知识库内检索；不传则用当前用户所有可访问的库。"
                    "无论传什么，都会与用户实际权限取交集（与 /api/search 同一套逻辑）。",
    )
    top_k: int | None = Field(
        default=None,
        ge=1,
        le=20,
        description="检索条数，不传则用服务端配置 RAG_TOP_K。",
    )
    conversation_id: int | None = Field(
        default=None,
        description="接着哪个会话继续问（Phase 9）。不传＝开启一个新会话，"
                    "新 id 会在响应里返回，后续轮次带上它即可。",
    )


class SourceItem(BaseModel):
    """一条引用来源。

    index 与答案里出现的 [1][2] 编号**一一对应** —— 只包含真正拼进 Prompt 的资料，
    被上下文长度截掉的不会出现在这里（否则编号会错位）。
    """

    index: int = Field(description="引用编号，对应答案中的 [index]")
    chunk_id: int
    document_id: int
    document_name: str
    knowledge_base_id: int
    page_number: int | None = Field(default=None, description="PDF 的页码；txt/md 为 null")
    score: float | None = Field(
        default=None,
        description=(
            "余弦相似度，越大越相关。**文档级命中为 null** —— "
            "Agent 的文档任务（总结/对比）取的是整篇文档，没有「相似度」这个概念；"
            "前端对 null 显示「整篇文档」。编一个 1.0 会显示成「相似度 100%」，是假精度"
        ),
    )
    retrieval_path: Literal["vector", "keyword", "both"] | None = Field(
        default=None,
        description="召回来源：vector=仅向量路；keyword=仅关键词路（score 是词项覆盖率）、"
                    "both=两路都命中；null=非检索命中（如整篇文档）。前端对 keyword 显示「关键词匹配」",
    )
    snippet: str = Field(description="正文摘要，便于前端展示引用")

    transcribed: bool = Field(
        default=False,
        description="true 表示这段文字由视觉模型从扫描页转录而来，不是文档自带的文本层 —— "
                    "它可能读错数字或丢掉表格列归属。前端据此在引用上标注「转录」，"
                    "因为「可溯源」对转录块的含义比对文本层弱一层。",
    )


class ChatUsage(BaseModel):
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None


class ChatResponse(BaseModel):
    query: str
    answer: str
    hit: bool = Field(
        description="检索是否返回了结果。false 时**不会调用大模型**，直接返回固定提示语。"
                    "注意：它是「检索层有没有拿到东西」，不等于「资料真的回答了问题」——"
                    "只要用户有可访问的知识库，Milvus 总会返回 top_k 条（它没有相似度阈值），"
                    "所以「库里没这个内容」时 hit 仍是 true，改由模型照提示词回「资料不足」。"
    )
    sources: list[SourceItem]
    answer_mode: str | None = Field(
        default=None,
        description="答案的来源方式。`faq` = 命中知识库常见问题，直接返回标准答案"
                    "（此时 sources 为空、model 为 null —— 没检索也没调模型）；"
                    "其余情况为 null。Agent 那条路另有 grounded/no_evidence/smalltalk 三种。",
    )
    faq_id: int | None = Field(
        default=None, description="命中常见问题时的 FAQ id（非命中为 null）"
    )
    searched_kb_ids: list[int] | None = Field(
        default=None, description="本次实际参与检索的知识库 id；null 表示系统管理员（不受限）"
    )
    model: str | None = Field(default=None, description="未命中时为 null（没有调用模型）")
    usage: ChatUsage | None = None
    finish_reason: str | None = None
    reranked: bool = Field(
        default=False,
        description="检索结果是否经过重排（Phase 7）。false 时原因看 rerank_skipped_reason",
    )
    rerank_skipped_reason: str | None = Field(
        default=None,
        description="没重排的原因：disabled=本次未启用（含全局开关关闭）／no_scope=没有可访问的知识库／"
                    "single_candidate=候选不足 2 条／failed=重排服务失败已降级。reranked=true 时为 null",
    )
    skipped_orphans: int = Field(
        default=0, description="因命中孤儿向量而被跳过的条数（不为 0 说明检索结果被吃掉了几条）"
    )
    citation_invalid: list[int] = Field(
        default_factory=list,
        description=(
            "本次答案里**越界**的引用编号（模型写了 [7] 而实际只有 3 条资料），"
            "由 `app/rag/citation_guard.py` 在校验时剔掉并补一句说明。"
            "空列表 = 这次引用全对。"
            "⚠️ 度量引用正确率必须读这个字段：答案文本里的越界编号已经被删掉了，"
            "只数文本会得到虚假的 100%。"
        ),
    )
    conversation_id: int | None = Field(
        default=None,
        description="本次问答所属的会话 id（Phase 9）。首次不传 conversation_id 时由后端隐式创建，"
                    "把这个 id 存下来、后续轮次带上，就能接着上文问。",
    )
    message_id: int | None = Field(
        default=None,
        description="本次助手回答落库后的消息 id，供前端立即提交答案反馈（有用/没用）。",
    )
