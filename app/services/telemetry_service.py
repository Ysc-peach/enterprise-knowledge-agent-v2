"""全渠道问答遥测写入与管理员全局运营/成本看板聚合服务。"""

from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
import logging
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.core.observability import get_request_id, metrics_registry
from app.models.message_feedback import (
    RATING_DOWN,
    STATUS_EXPORTED_EVAL,
    STATUS_IGNORED,
    STATUS_OPEN,
    STATUS_RESOLVED_DOC,
    STATUS_RESOLVED_FAQ,
    MessageFeedback,
)
from app.repositories import telemetry_repository

logger = logging.getLogger(__name__)


def estimate_cost_usd(input_tokens: int, output_tokens: int) -> Decimal:
    in_cost = (Decimal(max(0, input_tokens)) / Decimal(1_000_000)) * Decimal(
        str(settings.LLM_INPUT_COST_PER_1M_USD)
    )
    out_cost = (Decimal(max(0, output_tokens)) / Decimal(1_000_000)) * Decimal(
        str(settings.LLM_OUTPUT_COST_PER_1M_USD)
    )
    return (in_cost + out_cost).quantize(Decimal("0.000001"))


def record_qa_event(
    db: Session,
    *,
    user_id: int,
    channel: str,
    mode: str,
    data: dict[str, Any],
    ttft_ms: int | None = None,
) -> None:
    """将一次问答结果写入无正文遥测表与 Prometheus 指标（失败静默告警，不阻断主链路）。"""
    usage = data.get("usage") or {}
    in_tok = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
    out_tok = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
    tot_tok = int(usage.get("total_tokens") or (in_tok + out_tok))

    answer_mode = data.get("answer_mode")
    effective_mode = "faq" if answer_mode == "faq" else (
        "catalog" if answer_mode == "catalog" else mode
    )
    hit = bool(data.get("hit", False))
    reranked = bool(data.get("reranked", False))
    rerank_degraded = bool(data.get("rerank_skipped_reason"))
    rewritten = bool(data.get("rewritten_query"))
    elapsed_ms = int(data.get("elapsed_ms") or 0)
    model_name = data.get("model")
    cost = estimate_cost_usd(in_tok, out_tok)

    metrics_registry.observe_qa(
        mode=effective_mode,
        hit=hit,
        channel=channel,
        input_tokens=in_tok,
        output_tokens=out_tok,
        rerank_degraded=rerank_degraded,
        elapsed_ms=elapsed_ms,
        ttft_ms=ttft_ms,
    )

    try:
        telemetry_repository.create(
            db,
            request_id=get_request_id(),
            user_id=user_id,
            conversation_id=data.get("conversation_id"),
            message_id=data.get("message_id"),
            channel=channel or "web",
            mode=effective_mode,
            hit=hit,
            answer_mode=answer_mode,
            reranked=reranked,
            rerank_degraded=rerank_degraded,
            rewritten=rewritten,
            model=model_name,
            input_tokens=in_tok,
            output_tokens=out_tok,
            total_tokens=tot_tok,
            estimated_cost_usd=cost,
            ttft_ms=ttft_ms,
            elapsed_ms=elapsed_ms,
        )
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.warning("写入 qa_telemetry 失败（不影响问答返回）：%s", exc)


def _percentile(values: list[int], pct: float) -> int:
    if not values:
        return 0
    arr = sorted(values)
    idx = int(round((pct / 100.0) * (len(arr) - 1)))
    idx = max(0, min(len(arr) - 1, idx))
    return int(arr[idx])


def get_admin_analytics_overview(db: Session, days: int = 7) -> dict[str, Any]:
    """管理员全公司运营与 Token 成本看板（纯无正文遥测聚合 + 差评闭环统计）。"""
    today = datetime.now().date()
    start_date = today - timedelta(days=days - 1)
    since = datetime.combine(start_date, datetime.min.time())

    rows = telemetry_repository.list_since(db, since)
    total = len(rows)
    active_users = len({r.user_id for r in rows})
    hit_count = sum(1 for r in rows if r.hit)
    faq_count = sum(1 for r in rows if r.mode == "faq")
    no_evidence_count = sum(1 for r in rows if not r.hit)
    rerank_degraded_count = sum(1 for r in rows if r.rerank_degraded)

    total_in = sum(r.input_tokens for r in rows)
    total_out = sum(r.output_tokens for r in rows)
    total_tok = sum(r.total_tokens for r in rows)
    total_cost = sum((Decimal(r.estimated_cost_usd) for r in rows), Decimal("0"))

    elapsed_list = [r.elapsed_ms for r in rows if r.elapsed_ms is not None]
    ttft_list = [r.ttft_ms for r in rows if r.ttft_ms is not None]

    # 按日期补零趋势
    day_buckets: dict[str, dict[str, Any]] = {}
    for offset in range(days):
        d = (start_date + timedelta(days=offset)).isoformat()
        day_buckets[d] = {
            "date": d,
            "total": 0,
            "faq_hits": 0,
            "rag_queries": 0,
            "agent_queries": 0,
            "no_evidence": 0,
            "total_tokens": 0,
            "cost_usd": Decimal("0"),
        }

    mode_buckets: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"count": 0, "hits": 0, "total_tokens": 0, "cost_usd": Decimal("0")}
    )
    model_buckets: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "count": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "cost_usd": Decimal("0"),
        }
    )

    for r in rows:
        d_key = r.created_at.date().isoformat() if r.created_at else today.isoformat()
        if d_key in day_buckets:
            b = day_buckets[d_key]
            b["total"] += 1
            if r.mode == "faq":
                b["faq_hits"] += 1
            elif r.mode == "agent":
                b["agent_queries"] += 1
            else:
                b["rag_queries"] += 1
            if not r.hit:
                b["no_evidence"] += 1
            b["total_tokens"] += r.total_tokens
            b["cost_usd"] += Decimal(r.estimated_cost_usd)

        mb = mode_buckets[r.mode]
        mb["count"] += 1
        if r.hit:
            mb["hits"] += 1
        mb["total_tokens"] += r.total_tokens
        mb["cost_usd"] += Decimal(r.estimated_cost_usd)

        model_key = r.model or "(未调用模型/FAQ)"
        mdl = model_buckets[model_key]
        mdl["count"] += 1
        mdl["input_tokens"] += r.input_tokens
        mdl["output_tokens"] += r.output_tokens
        mdl["total_tokens"] += r.total_tokens
        mdl["cost_usd"] += Decimal(r.estimated_cost_usd)

    daily_trend = [
        {**b, "cost_usd": float(b["cost_usd"].quantize(Decimal("0.000001")))}
        for b in day_buckets.values()
    ]
    by_mode = [
        {
            "mode": mode_name,
            "count": b["count"],
            "hit_rate": round(b["hits"] / b["count"], 4) if b["count"] else 0.0,
            "total_tokens": b["total_tokens"],
            "cost_usd": float(b["cost_usd"].quantize(Decimal("0.000001"))),
        }
        for mode_name, b in sorted(mode_buckets.items())
    ]
    by_model = [
        {
            "model": mdl_name,
            "count": b["count"],
            "input_tokens": b["input_tokens"],
            "output_tokens": b["output_tokens"],
            "total_tokens": b["total_tokens"],
            "cost_usd": float(b["cost_usd"].quantize(Decimal("0.000001"))),
        }
        for mdl_name, b in sorted(model_buckets.items(), key=lambda kv: -kv[1]["total_tokens"])
    ]

    # 差评闭环统计（全量待处理概览）
    fb_rows = db.execute(
        select(MessageFeedback.status, func.count(MessageFeedback.id))
        .where(MessageFeedback.rating == RATING_DOWN)
        .group_by(MessageFeedback.status)
    ).all()
    fb_map = {st: int(cnt) for st, cnt in fb_rows}
    feedback_summary = {
        "total_down": sum(fb_map.values()),
        "open_down": fb_map.get(STATUS_OPEN, 0),
        "resolved_faq": fb_map.get(STATUS_RESOLVED_FAQ, 0),
        "resolved_doc": fb_map.get(STATUS_RESOLVED_DOC, 0),
        "exported_eval": fb_map.get(STATUS_EXPORTED_EVAL, 0),
        "ignored": fb_map.get(STATUS_IGNORED, 0),
    }

    return {
        "days": days,
        "total_queries": total,
        "active_users": active_users,
        "hit_rate": round(hit_count / total, 4) if total else 0.0,
        "faq_hit_rate": round(faq_count / total, 4) if total else 0.0,
        "no_evidence_rate": round(no_evidence_count / total, 4) if total else 0.0,
        "rerank_degraded_count": rerank_degraded_count,
        "total_input_tokens": total_in,
        "total_output_tokens": total_out,
        "total_tokens": total_tok,
        "total_cost_usd": float(total_cost.quantize(Decimal("0.000001"))),
        "p50_elapsed_ms": _percentile(elapsed_list, 50),
        "p95_elapsed_ms": _percentile(elapsed_list, 95),
        "avg_ttft_ms": int(sum(ttft_list) / len(ttft_list)) if ttft_list else None,
        "daily_trend": daily_trend,
        "by_mode": by_mode,
        "by_model": by_model,
        "feedback_summary": feedback_summary,
    }
