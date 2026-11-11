"""评测指标：纯函数，不碰数据库、不碰网络、不调模型。

拆成纯函数有两个理由：
  1. 指标算错了比检索错了更难查 —— 它不报错，只是让数字看着正常。所以它必须能在
     零依赖下被单测（见 tests/test_eval_metrics.py），而不是等真跑评测时才发现分母错。
  2. harness 只负责"把检索结果取回来"，怎么算分与它无关 —— 换检索实现不影响指标口径。

一条贯穿全模块的口径：**分母为 0 时返回 None，不返回 0.0**。
"没测"和"测了但全错"是两件不同的事，混成 0 会让报告读起来像退步。
（同 `frontend/src/utils/vectorHealth.js` 里"读不到 ≠ 0"的既有口径。）
"""

from __future__ import annotations

from evaluation.dataset import normalize


def quote_found(items: list[dict], quote: str) -> int | None:
    """返回该证据文本**首次**出现在第几名（1 起），没出现返回 None。

    判定用归一后的子串包含，而不是 chunk id：标注绑 id 的话，调一次分块参数
    整套评测就静默失效。归一规则与 Tier 0 守卫共用 `dataset.normalize`。
    """
    target = normalize(quote)
    if not target:
        return None
    for rank, item in enumerate(items, start=1):
        if target in normalize(item.get("content") or ""):
            return rank
    return None


def evaluate(
    cases: list[dict] | tuple[dict, ...],
    retrieved: dict[str, list[dict]],
    k: int = 5,
    non_current_docs: set[str] | frozenset[str] = frozenset(),
) -> dict:
    """按用例集与检索结果算指标。

    参数
      `cases`      用例列表（`Suite.cases()` 的形状，指标层不认套件、只吃这份数据）
      `retrieved`  `{case_id: [结果项...]}`，结果项至少含 `content` 与 `document_name`，
                   顺序即名次（第 0 条是第 1 名）
      `k`          只在前 k 名内判定 —— 与 recall@k 同一口径，MRR 也用同一个 k，
                   否则两个数一个看前 5 一个看全部，并排看会得出矛盾结论
      `non_current_docs`  已知非现行的文档名（用于泄漏计数）

    返回见 `_shape` 注释；调用方（report.py）负责落盘与比较。
    """
    graded = [c for c in cases if c.get("expect")]
    refusals = [c for c in cases if not c.get("expect")]

    hits: list[int | None] = []
    misses: list[dict] = []
    for case in graded:
        items = list(retrieved.get(case["id"], []))[:k]
        ranks = [r for r in (quote_found(items, e["quote"]) for e in case["expect"]) if r]
        hits.append(min(ranks) if ranks else None)
        if not ranks:
            misses.append({
                "id": case["id"], "category": case.get("category"),
                "question": case.get("question"),
                "top_docs": [i.get("document_name") for i in items[:3]],
            })

    leaks = [
        {"id": case["id"], "document_name": item.get("document_name")}
        for case in cases
        for item in retrieved.get(case["id"], [])
        if item.get("document_name") in non_current_docs
    ]

    return {
        "k": k,
        "recall_at_k": ratio(sum(1 for h in hits if h), len(hits)),
        "mrr": ratio(sum(1.0 / h for h in hits if h), len(hits)),
        "per_category": _per_category(graded, hits),
        "samples": {
            "graded": len(graded),      # 有期望证据、参与 recall/MRR 的条数
            "refusal": len(refusals),   # 该拒答的条数（Tier 1 只数样本，判定在 Tier 2）
        },
        # 🔴 唯一的硬门禁：非现行文档被召回的次数。目标恒为 0，非 0 即退出码非 0。
        # 它比任何质量数字都重要 —— 质量差是"不够好"，这个是"给了错依据"。
        "retired_leak_count": len(leaks),
        "retired_leaks": leaks,
        "misses": misses,
    }


def ratio(numerator: float, denominator: int) -> float | None:
    """分母为 0 → None（不是 0.0）。

    公开（原 `_ratio`）：Tier 2 的判分器要用**同一个**"读不到 ≠ 0"口径。
    两处各写一份，迟早出现"1a 说没测、2 说 0 分"—— 那是报告里的自相矛盾，
    比指标缺失更难查。
    """
    if denominator == 0:
        return None
    return round(numerator / denominator, 4)


def _per_category(graded: list[dict], hits: list[int | None]) -> dict:
    """按类别分组。**空类别不出现**在结果里 —— 报告要能区分"0 分"和"没测"。"""
    buckets: dict[str, list[int | None]] = {}
    for case, hit in zip(graded, hits):
        buckets.setdefault(case.get("category") or "(未分类)", []).append(hit)
    return {
        cat: {
            "recall_at_k": ratio(sum(1 for h in group if h), len(group)),
            "n": len(group),
        }
        for cat, group in sorted(buckets.items())
    }
