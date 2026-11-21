"""分数探针纯函数的测试。

和 `test_eval_metrics.py` 同一个理由：**全部喂合成数据**，不碰真反例集。
这里要测的是"算得对不对"，拿真语料测就成了用被测物测被测物 ——
语料一改期望值就得跟着改，算错了永远发现不了。

真正联网的那一半（`probe_suite`）刻意不在这里测：它要 embedding key、
要几百次外部调用，属于"手工跑一次看分布"的工具，不是门禁。
但**它的判定口径**（哪条算正样本的分、哪条要排除、几样本才敢下结论）
全在下面这些纯函数里，所以那些都能被钉住。
"""

import pytest

from evaluation import score_probe
from evaluation.score_probe import (
    LABEL_NEG,
    LABEL_POS,
    LABEL_TRAP,
    MIN_VERDICT_N,
    _MemoryStore,
    _block,
    _collect,
    _percentile,
    _sample_score,
    _sweep,
    describe,
    label_of,
)
from app.rag.vector_store import ChunkVector


# ==================== 合成数据 ====================


def _result(rank: int, score: float, *, doc="X.md", path="both",
            quote=False, expect_doc=True, vector_score=None) -> dict:
    return {
        "rank": rank,
        "document_name": doc,
        "score": score,
        "vector_score": vector_score,
        "retrieval_path": path,
        "has_expected_quote": quote,
        "is_expected_doc": expect_doc,
    }


def _record(label: str, *, results=None, quote_rank=None, case_id="c1") -> dict:
    return {
        "suite": "s", "arm": "hybrid", "case_id": case_id,
        "category": "policy_fact", "label": label, "question": "q",
        "expected": ["X"], "first_quote_rank": quote_rank,
        "search": {"searched_kb_ids": [1], "n_results": len(results or []),
                   "candidate_k": 5, "reranked": False,
                   "rerank_skipped_reason": "disabled",
                   "skipped_orphans": 0, "dropped_non_current": 0},
        "results": results or [],
    }


# ==================== 分位数与描述统计 ====================


def test_percentile_handles_single_value_and_endpoints():
    assert _percentile([0.5], 50) == 0.5
    vals = [0.1, 0.2, 0.3, 0.4]
    assert _percentile(vals, 0) == 0.1
    assert _percentile(vals, 100) == 0.4
    assert _percentile(vals, 50) == pytest.approx(0.25)


def test_percentile_rejects_empty_sequence():
    with pytest.raises(ValueError):
        _percentile([], 50)


def test_describe_returns_none_for_no_samples():
    """没有样本 → None，不是 0.0。

    0.0 会被下游读成"分数极低"，于是"这条路径没有负样本"变成
    "这条路径的负样本分数很低"，两种结论正好相反。
    """
    assert describe([]) is None
    assert describe([0.3, 0.1])["min"] == 0.1
    assert describe([0.3, 0.1])["max"] == 0.3


# ==================== 标签 ====================


def test_no_answer_wins_over_must_refuse():
    """`no_answer` 必须先判。

    现有 9 条负样本全部同时带 `must_refuse: true`。判定顺序一换，
    它们会全部落进 `trap`，负样本变成 0 条 —— 而统计不会报错，
    只会给出"负样本：无"的空表，看着像"这批用例没有负样本"。
    """
    assert label_of({"category": "no_answer", "must_refuse": True, "expect": []}) == LABEL_NEG


def test_refusal_without_no_answer_is_a_trap_not_a_negative():
    """时效陷阱：库里**有**那份文档，只是已废止。

    把它算进负样本会把阈值算高（它分数天然高），而它本来是被
    `_hydrate` 的时效复核挡掉的，与分数无关。
    """
    assert label_of({"category": "freshness", "must_refuse": True, "expect": []}) == LABEL_TRAP


def test_case_with_expectations_is_positive():
    assert label_of({"category": "policy_fact", "expect": [{"doc": "X", "quote": "q"}]}) == LABEL_POS


def test_neither_expectation_nor_refusal_is_not_counted_as_positive():
    """形状有问题的用例单独归一类，不塞进正样本凑数。"""
    assert label_of({"category": "policy_fact", "must_refuse": False, "expect": []}) == "other"


# ==================== 取哪个分数 ====================


def test_positive_score_follows_the_quote_not_the_document_name():
    """正样本的分必须取**装着标注证据那一块**的分，不能取"同名文档里最高的分"。

    这是踩出来的 bug：exp-006 的 top-1 落在 `attendance-leave.md` 的第 5 块，
    那块正文是「第 1.1 条 工作时间 … 第 2.3 条 年假」，**没有**那句
    「需提供二级及以上医院出具的疾病证明书」，重排给它 0.054 分完全正确。
    按文档名判会把它读成"正样本只有 0.054"，进而得出"重排分数不可用"的错误结论。

    这条用例把两个分数拉开（0.95 与 0.42）就是为了让两种实现给出不同答案。
    """
    rec = _record(LABEL_POS, quote_rank=2, results=[
        _result(1, 0.95, quote=False),   # 同名文档，但不含证据
        _result(2, 0.42, quote=True),    # 真正装着证据的那一块
    ])
    assert _sample_score(rec)[0] == 0.42


def test_unhit_positive_is_excluded_not_scored_zero():
    """一块都没装着证据 = 召回失败，给 None 而不是 0。

    给 0 会把"没命中"混进"命中了但分低"，正样本下界被拉到一个根本没发生的分数上。
    """
    rec = _record(LABEL_POS, quote_rank=None, results=[_result(1, 0.8, quote=False)])
    assert _sample_score(rec) == (None, None, None)


def test_negative_uses_top1_score():
    rec = _record(LABEL_NEG, results=[
        _result(1, 0.61, doc="A.md", expect_doc=False),
        _result(2, 0.20, doc="B.md", expect_doc=False),
    ])
    assert _sample_score(rec)[0] == 0.61


def test_negative_with_no_results_yields_none_not_zero():
    """负样本一条都没召回是好消息，但不能记成 0 分 ——
    那会让"分数判出来的"这句结论站不住。"""
    assert _sample_score(_record(LABEL_NEG, results=[]))[0] is None


def test_third_value_carries_the_pre_rerank_score():
    """重排臂里同一条结果还带着重排前的分，用于对比"阈值加在哪一层"。"""
    rec = _record(LABEL_POS, quote_rank=1, results=[
        _result(1, 0.88, quote=True, vector_score=0.70),
    ])
    assert _sample_score(rec) == (0.88, "both", 0.70)


# ==================== 分组与可分性 ====================


def test_collect_applies_the_same_exclusion_to_both_score_kinds():
    """两个口径必须排除同一批样本。

    分开实现时最容易出现的不对称是"score 那栏排除了未命中，余弦那栏忘了排除"——
    它不会报错，只会让两张表分母对不上，而没人会发现。
    """
    records = [
        _record(LABEL_POS, quote_rank=1, results=[_result(1, 0.9, quote=True, vector_score=0.7)]),
        _record(LABEL_POS, quote_rank=None, results=[_result(1, 0.8, vector_score=0.6)], case_id="c2"),
        _record(LABEL_NEG, results=[_result(1, 0.5, expect_doc=False, vector_score=0.4)], case_id="c3"),
    ]
    pooled_score, _ = _collect(records, 0)
    pooled_pre, _ = _collect(records, 2)

    assert pooled_score[LABEL_POS] == [0.9]
    assert pooled_pre[LABEL_POS] == pytest.approx([0.7])


def test_verdict_requires_min_samples_on_both_sides():
    """样本不足时不给"可分"结论。

    manufacturing 的 hybrid 臂里 `vector` 那一层恰好 1 条正样本、1 条负样本，
    gap=+0.008 —— 机器会报"✅ 可分"，其实是一个样本跟另一个样本比大小。
    """
    thin = _block([0.616], [0.609])
    assert thin["enough_samples"] is False
    assert thin["separable"] is None

    enough_pos = [0.6] * MIN_VERDICT_N
    enough_neg = [0.4] * MIN_VERDICT_N
    thick = _block(enough_pos, enough_neg)
    assert thick["enough_samples"] is True
    assert thick["separable"] is True
    assert thick["gap"] == pytest.approx(0.2)


def test_equal_boundary_is_not_separable():
    """最弱正样本 == 最强负样本时不算可分：阈值取那个值会同时命中两边。"""
    out = _block([0.5] * 3, [0.5] * 3)
    assert out["separable"] is False


def test_missing_side_makes_gap_none():
    out = _block([], [0.5] * 3)
    assert out["gap"] is None
    assert out["enough_samples"] is False


def test_sweep_is_monotonic_in_the_right_directions():
    """阈值升高：正样本保住率不升，负样本拦住率不降。

    这两个方向反了说明判定写反了（比如把 >= 写成 <=），
    而那种错只会让扫描表看起来"每一行都差不多"，不会报错。
    """
    rows = _sweep([0.2, 0.5, 0.8], [0.1, 0.3, 0.6], [0.0, 0.3, 0.5, 0.9])
    kept = [r["pos_kept"] for r in rows]
    blocked = [r["neg_blocked"] for r in rows]
    assert kept == sorted(kept, reverse=True)
    assert blocked == sorted(blocked)
    assert rows[0]["pos_kept"] == 1.0
    assert rows[-1]["neg_blocked"] == 1.0


# ==================== 内存向量后端 ====================


def _vec(chunk_id: int, kb: int, values: list[float]) -> ChunkVector:
    return ChunkVector(
        chunk_id=chunk_id, document_id=chunk_id, knowledge_base_id=kb,
        page_number=None, vector=values,
    )


def test_memory_store_ranks_by_cosine():
    store = _MemoryStore()
    store.upsert([_vec(1, 1, [1.0, 0.0]), _vec(2, 1, [0.0, 1.0])])

    hits = store.search([1.0, 0.0], [1], 2)
    assert [h.chunk_id for h in hits] == [1, 2]
    assert hits[0].score == pytest.approx(1.0)
    assert hits[1].score == pytest.approx(0.0)


def test_memory_store_empty_scope_returns_nothing():
    """空 kb 范围必须返回空，**绝不能**当成"不过滤"去搜全库。

    `vector_store.search` 里那一条是防越权的硬检查（空范围被当成不过滤
    等于越权），内存版如果有意无意放宽，探针会在一个生产不存在的范围上
    量出分布，而看起来一切正常。
    """
    store = _MemoryStore()
    store.upsert([_vec(1, 1, [1.0, 0.0])])
    assert store.search([1.0, 0.0], [], 5) == []


def test_memory_store_none_scope_means_everything():
    store = _MemoryStore()
    store.upsert([_vec(1, 1, [1.0, 0.0]), _vec(2, 2, [1.0, 0.0])])
    assert len(store.search([1.0, 0.0], None, 5)) == 2


def test_memory_store_filters_by_kb_and_truncates():
    store = _MemoryStore()
    store.upsert([
        _vec(1, 1, [1.0, 0.0]),
        _vec(2, 1, [0.9, 0.1]),
        _vec(3, 2, [1.0, 0.0]),
    ])
    hits = store.search([1.0, 0.0], [1], 1)
    assert [h.chunk_id for h in hits] == [1]
    assert len(store.search([1.0, 0.0], [1], 5)) == 2


def test_memory_store_is_scale_invariant():
    """余弦不受向量长度影响：同一个方向的向量必须同分。

    bge-m3 出来的向量通常已单位化，但实现不能依赖这一点 ——
    哪天换了模型没归一，点积会整体偏大而没人知道。
    """
    store = _MemoryStore()
    store.upsert([_vec(1, 1, [3.0, 0.0]), _vec(2, 1, [1.0, 0.0])])
    hits = store.search([5.0, 0.0], [1], 2)
    assert hits[0].score == pytest.approx(hits[1].score)
