"""Agent v2 结构化决策输出（Pydantic Schemas）与兼容解析器。

支持同时解析：
  1. 标准 JSON / Markdown ```json``` 代码块（严格经 Pydantic 校验）；
  2. 传统精简指令格式（`SEARCH` / `DOCS: a | b` / `LIST` / `SKIP`、`SUFFICIENT` / `RETRY: ...`），
     确保切换任意 OpenAI 兼容模型或兼容既有单测时零脆弱性。
"""

import json
import re
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

_JSON_BLOCK_RE = re.compile(r"\{[\s\S]*\}")


class RewriteDecision(BaseModel):
    """多轮指代消解 / Query 改写结构化输出。"""

    needs_rewrite: bool = False
    standalone_query: str = ""


class AnalyzeDecision(BaseModel):
    """路由调度器结构化输出。"""

    mode: Literal["search", "docs", "list", "skip"] = "search"
    doc_names: list[str] = Field(default_factory=list)
    reason: str = ""


class EvaluateDecision(BaseModel):
    """检索证据评估器结构化输出。"""

    sufficient: bool = True
    missing_aspects: str | None = None
    refined_query: str | None = None


def _try_extract_json(text: str) -> dict | None:
    raw = (text or "").strip()
    if not raw or "{" not in raw:
        return None
    m = _JSON_BLOCK_RE.search(raw)
    if not m:
        return None
    try:
        parsed = json.loads(m.group(0))
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def parse_analyze_decision(text: str, *, max_docs: int = 3) -> AnalyzeDecision:
    """优先尝试 JSON + Pydantic 校验，失败平滑回退到精简指令格式。"""
    data = _try_extract_json(text)
    if data is not None:
        try:
            dec = AnalyzeDecision.model_validate(data)
            cleaned_names = [n.strip()[:40] for n in dec.doc_names if n and n.strip()][:max_docs]
            if dec.mode == "docs" and not cleaned_names:
                return AnalyzeDecision(mode="search", doc_names=[], reason=dec.reason)
            return AnalyzeDecision(mode=dec.mode, doc_names=cleaned_names, reason=dec.reason)
        except ValidationError:
            pass

    t = (text or "").strip()
    m = re.search(r"DOCS?\s*[:：]\s*(.+)", t, re.I)
    if m:
        names = [x.strip() for x in re.split(r"[|｜,，、/]", m.group(1)) if x.strip()]
        names = [n[:40] for n in names[:max_docs]]
        return AnalyzeDecision(mode="docs", doc_names=names) if names else AnalyzeDecision(mode="search")

    u = t.upper()
    if "SKIP" in u or u.startswith("NO"):
        return AnalyzeDecision(mode="skip")
    if "LIST" in u:
        return AnalyzeDecision(mode="list")
    return AnalyzeDecision(mode="search")


def parse_evaluate_decision(text: str) -> EvaluateDecision:
    """优先尝试 JSON + Pydantic 校验，失败平滑回退到 `RETRY: ...` / `SUFFICIENT`。"""
    data = _try_extract_json(text)
    if data is not None:
        try:
            dec = EvaluateDecision.model_validate(data)
            rq = (dec.refined_query or "").strip().splitlines()[0][:200] if dec.refined_query else None
            if not dec.sufficient and not rq:
                return EvaluateDecision(sufficient=True, missing_aspects=dec.missing_aspects, refined_query=None)
            return EvaluateDecision(
                sufficient=dec.sufficient,
                missing_aspects=dec.missing_aspects,
                refined_query=rq,
            )
        except ValidationError:
            pass

    t = (text or "").strip()
    m = re.search(r"RETRY\s*[:：]\s*(.+)", t, re.I)
    if m:
        new_query = m.group(1).strip().splitlines()[0][:200]
        if new_query:
            return EvaluateDecision(sufficient=False, refined_query=new_query)
    return EvaluateDecision(sufficient=True)


def parse_rewrite_decision(text: str, *, original_query: str) -> RewriteDecision:
    """解析多轮 Query 改写输出；异常或空结果一律回退原问句。"""
    data = _try_extract_json(text)
    if data is not None:
        try:
            dec = RewriteDecision.model_validate(data)
            q = (dec.standalone_query or "").strip().splitlines()[0][:300]
            if dec.needs_rewrite and q and q != original_query.strip():
                return RewriteDecision(needs_rewrite=True, standalone_query=q)
            return RewriteDecision(needs_rewrite=False, standalone_query=original_query)
        except ValidationError:
            pass

    line = (text or "").strip().splitlines()[0][:300] if (text or "").strip() else ""
    if line and line != original_query.strip():
        return RewriteDecision(needs_rewrite=True, standalone_query=line)
    return RewriteDecision(needs_rewrite=False, standalone_query=original_query)
