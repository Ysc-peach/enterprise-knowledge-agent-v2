"""管理员质量运营（Bad Case 飞轮）与全公司运营看板的请求/响应模型。"""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.models.knowledge_base_faq import ANSWER_MAX_LENGTH, QUESTION_MAX_LENGTH
from app.models.message_feedback import RESOLUTION_NOTE_MAX_LENGTH

FeedbackStatus = Literal[
    "open", "resolved_faq", "resolved_doc", "exported_eval", "ignored"
]


class AdminFeedbackItem(BaseModel):
    id: int
    message_id: int
    conversation_id: int
    user_id: int
    username: str
    rating: str
    reason: str | None = None
    comment: str | None = None
    status: str
    handled_by: int | None = None
    handled_at: datetime | None = None
    resolution_note: str | None = None
    linked_faq_id: int | None = None
    question: str = ""
    answer: str = ""
    answer_mode: str | None = None
    kb_ids: list[int] = Field(default_factory=list)
    sources: list[dict[str, Any]] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class AdminFeedbackListOut(BaseModel):
    items: list[AdminFeedbackItem]
    total: int


class AdminFeedbackUpdate(BaseModel):
    status: FeedbackStatus
    resolution_note: str | None = Field(default=None, max_length=RESOLUTION_NOTE_MAX_LENGTH)


class AdminFeedbackToFaqRequest(BaseModel):
    knowledge_base_id: int = Field(ge=1)
    question: str = Field(min_length=1, max_length=QUESTION_MAX_LENGTH)
    answer: str = Field(min_length=1, max_length=ANSWER_MAX_LENGTH)
    aliases: list[str] | None = Field(default=None, max_length=20)
    sort_order: int = Field(default=0, ge=0)
    resolution_note: str | None = Field(default=None, max_length=RESOLUTION_NOTE_MAX_LENGTH)


class EvalExportCase(BaseModel):
    id: str
    category: str
    query: str
    expected_doc_keywords: list[str] = Field(default_factory=list)
    expected_quotes: list[str] = Field(default_factory=list)
    source_feedback_id: int
    reason: str | None = None
    comment: str | None = None
    bad_answer_preview: str = ""


class EvalExportOut(BaseModel):
    exported_at: datetime
    count: int
    cases: list[EvalExportCase]


class AnalyticsDailyPoint(BaseModel):
    date: str
    total: int
    faq_hits: int
    rag_queries: int
    agent_queries: int
    no_evidence: int
    total_tokens: int
    cost_usd: float


class AnalyticsModeRow(BaseModel):
    mode: str
    count: int
    hit_rate: float
    total_tokens: int
    cost_usd: float


class AnalyticsModelRow(BaseModel):
    model: str
    count: int
    input_tokens: int
    output_tokens: int
    total_tokens: int
    cost_usd: float


class AnalyticsFeedbackSummary(BaseModel):
    total_down: int
    open_down: int
    resolved_faq: int
    resolved_doc: int
    exported_eval: int
    ignored: int


class AdminAnalyticsOverviewOut(BaseModel):
    days: int
    total_queries: int
    active_users: int
    hit_rate: float
    faq_hit_rate: float
    no_evidence_rate: float
    rerank_degraded_count: int
    total_input_tokens: int
    total_output_tokens: int
    total_tokens: int
    total_cost_usd: float
    p50_elapsed_ms: int
    p95_elapsed_ms: int
    avg_ttft_ms: int | None = None
    daily_trend: list[AnalyticsDailyPoint]
    by_mode: list[AnalyticsModeRow]
    by_model: list[AnalyticsModelRow]
    feedback_summary: AnalyticsFeedbackSummary
