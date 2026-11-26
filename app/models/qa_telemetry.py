"""全渠道问答运营与成本遥测表（M6 迁移）。

⚠️ 安全硬红线：**本表严禁存放任何用户提问原文、模型回答正文或文档摘录**，
仅记录纯数值与枚举指标（模式、命中状态、Token 消耗、估算成本、耗时），
因此管理员全局看板可直接按日期/模式/模型聚合，零撤权泄漏风险。
"""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, DateTime, Index, Integer, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class QaTelemetry(Base):
    """一次问答请求的无正文运营指标快照。"""

    __tablename__ = "qa_telemetry"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_id: Mapped[str | None] = mapped_column(
        String(64), index=True, nullable=True, comment="全链路请求 ID（X-Request-ID）"
    )
    user_id: Mapped[int] = mapped_column(
        Integer, index=True, nullable=False, comment="提问用户 ID（无外键，避免删用户冲突）"
    )
    conversation_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="关联会话 ID"
    )
    message_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="关联助手消息 ID"
    )
    channel: Mapped[str] = mapped_column(
        String(32), default="web", server_default="web", nullable=False,
        comment="渠道标识：web / wecom / feishu / api",
    )
    mode: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="问答路径：rag / agent / faq / catalog"
    )
    hit: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", nullable=False, comment="是否有依据命中"
    )
    answer_mode: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="细粒度回答模式（grounded / faq / no_evidence / catalog 等）"
    )
    reranked: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", nullable=False, comment="是否执行了重排"
    )
    rerank_degraded: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", nullable=False, comment="重排是否发生降级"
    )
    rewritten: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", nullable=False, comment="是否触发多轮查询改写"
    )
    model: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="实际调用的模型名称（FAQ 命中或拒答为 null）"
    )
    input_tokens: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    output_tokens: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    total_tokens: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    estimated_cost_usd: Mapped[Decimal] = mapped_column(
        Numeric(10, 6), default=Decimal("0"), server_default="0", nullable=False,
        comment="按配置单价估算的本次调用成本（USD）",
    )
    ttft_ms: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="流式首字延迟（毫秒）"
    )
    elapsed_ms: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False, comment="端到端耗时（毫秒）"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), index=True, nullable=False
    )

    __table_args__ = (
        Index("ix_telemetry_user_created", "user_id", "created_at"),
        Index("ix_telemetry_mode_hit", "mode", "hit", "created_at"),
    )

    def __repr__(self) -> str:
        return f"<QaTelemetry id={self.id} mode={self.mode} hit={self.hit} tokens={self.total_tokens}>"
