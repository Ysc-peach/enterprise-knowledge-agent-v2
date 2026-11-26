"""全渠道无正文问答遥测（qa_telemetry）的数据访问层。"""

from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.qa_telemetry import QaTelemetry


def create(
    db: Session,
    *,
    request_id: str | None,
    user_id: int,
    conversation_id: int | None,
    message_id: int | None,
    channel: str,
    mode: str,
    hit: bool,
    answer_mode: str | None,
    reranked: bool,
    rerank_degraded: bool,
    rewritten: bool,
    model: str | None,
    input_tokens: int,
    output_tokens: int,
    total_tokens: int,
    estimated_cost_usd: Decimal,
    ttft_ms: int | None,
    elapsed_ms: int,
) -> QaTelemetry:
    row = QaTelemetry(
        request_id=request_id,
        user_id=user_id,
        conversation_id=conversation_id,
        message_id=message_id,
        channel=channel,
        mode=mode,
        hit=hit,
        answer_mode=answer_mode,
        reranked=reranked,
        rerank_degraded=rerank_degraded,
        rewritten=rewritten,
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
        estimated_cost_usd=estimated_cost_usd,
        ttft_ms=ttft_ms,
        elapsed_ms=elapsed_ms,
    )
    db.add(row)
    db.flush()
    return row


def list_since(db: Session, since: datetime) -> list[QaTelemetry]:
    return list(
        db.scalars(
            select(QaTelemetry)
            .where(QaTelemetry.created_at >= since)
            .order_by(QaTelemetry.created_at.asc())
        )
    )


def count_total_since(db: Session, days: int) -> int:
    since = datetime.now() - timedelta(days=days)
    return db.scalar(
        select(func.count(QaTelemetry.id)).where(QaTelemetry.created_at >= since)
    ) or 0
