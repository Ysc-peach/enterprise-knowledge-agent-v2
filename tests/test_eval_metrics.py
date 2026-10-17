"""指标纯函数的测试。

这里**不用真实 cases.jsonl**，全部喂合成数据：要测的是"算得对不对"，
如果拿真语料测，语料一改、期望指标就得跟着改 —— 那等于用被测物测被测物，
指标算错了永远发现不了。
"""

import pytest

from evaluation import metrics


def _item(doc: str, content: str) -> dict:
    return {"document_name": doc, "content": content}


def _case(cid: str, quote: str | None, category: str = "policy_fact", doc: str = "X"):
    expect = [] if quote is None else [{"doc": doc, "quote": quote}]
    return {"id": cid, "category": category, "question": f"问题 {cid}", "expect": expect}


TWO_CASES = [_case("a", "住宿 800 元"), _case("b", "年假 5 天")]


def test_all_hit_gives_perfect_recall_and_mrr():
    retrieved = {
        "a": [_item("X", "住宿 800 元/晚")],
        "b": [_item("Y", "享受带薪年假 5 天")],
    }
    out = metrics.evaluate(TWO_CASES, retrieved, k=5)

    assert out["recall_at_k"] == 1.0
    assert out["mrr"] == 1.0
    assert out["misses"] == []


def test_half_hit_gives_half_recall():
    retrieved = {
        "a": [_item("X", "住宿 800 元/晚")],
        "b": [_item("Y", "婚假 3 天")],
    }
    out = metrics.evaluate(TWO_CASES, retrieved, k=5)

    assert out["recall_at_k"] == 0.5
    assert [m["id"] for m in out["misses"]] == ["b"]


def test_mrr_uses_first_hit_rank():
    """a 第 1 名命中、b 第 3 名命中 → MRR = (1 + 1/3) / 2。"""
    retrieved = {
        "a": [_item("X", "住宿 800 元")],
        "b": [_item("Y", "无关"), _item("Z", "还是无关"), _item("W", "请休年假 5 天")],
    }
    out = metrics.evaluate(TWO_CASES, retrieved, k=5)

    assert out["recall_at_k"] == 1.0
    assert out["mrr"] == pytest.approx((1 + 1 / 3) / 2, abs=1e-4)


def test_hit_beyond_k_does_not_count():
    """第 6 名命中不算进 recall@5 —— 名次截断必须真的生效。

    这条很容易写错成"先算命中再截断"，那样 recall@5 和 recall@全部 会相等，
    而报告里它俩的含义完全不同（前者是"用户看得到的"）。
    """
    items = [_item("N", "无关内容") for _ in range(5)] + [_item("X", "住宿 800 元")]
    out = metrics.evaluate([_case("a", "住宿 800 元")], {"a": items}, k=5)

    assert out["recall_at_k"] == 0.0, "第 6 名被算进 recall@5 了 —— 截断没生效"

    out_all = metrics.evaluate([_case("a", "住宿 800 元")], {"a": items}, k=6)
    assert out_all["recall_at_k"] == 1.0, "k=6 时该命中 —— 说明截断逻辑不是单纯写死 5"


def test_quote_matching_survives_punctuation_and_spacing():
    """人工抄写的标点/空格差异不该判成"没命中"。"""
    out = metrics.evaluate(
        [_case("a", "住宿标准：经理级 800 元/晚。")],
        {"a": [_item("X", "住宿标准:经理级800元/晚")]},
        k=3,
    )
    assert out["recall_at_k"] == 1.0


# ==================== 分母为 0 的口径 ====================


def test_no_graded_cases_gives_none_not_zero():
    """一条能判命中的用例都没有 → None，不是 0.0。

    0.0 会被读成"检索全坏了"，None 才是"这次没测到东西"。
    """
    out = metrics.evaluate([_case("a", None)], {}, k=5)

    assert out["recall_at_k"] is None
    assert out["mrr"] is None
    assert out["samples"]["graded"] == 0
    assert out["samples"]["refusal"] == 1


def test_empty_retrieval_counts_as_miss_not_crash():
    out = metrics.evaluate(TWO_CASES, {}, k=5)

    assert out["recall_at_k"] == 0.0
    assert {m["id"] for m in out["misses"]} == {"a", "b"}


# ==================== 分类与泄漏 ====================


def test_per_category_counts_and_omits_empty_categories():
    cases = [
        _case("a", "住宿 800 元", category="policy_fact"),
        _case("b", "第 3.2 条", category="term_lookup"),
        _case("c", None, category="no_answer"),
    ]
    retrieved = {"a": [_item("X", "住宿 800 元")], "b": [_item("Y", "无关")]}
    out = metrics.evaluate(cases, retrieved, k=5)

    assert out["per_category"]["policy_fact"] == {"recall_at_k": 1.0, "n": 1}
    assert out["per_category"]["term_lookup"] == {"recall_at_k": 0.0, "n": 1}
    # no_answer 类没有 expect，不参与 recall 分组；报告里它必须"缺席"而不是显示 0 分，
    # 否则"这一类全过了"是假的 —— 实际是一条都没判。
    assert "no_answer" not in out["per_category"]


def test_retired_leak_count_is_zero_when_clean():
    retrieved = {"a": [_item("现行版", "住宿 800 元")], "b": [_item("现行版", "年假 5 天")]}
    out = metrics.evaluate(TWO_CASES, retrieved, k=5, non_current_docs={"旧版"})

    assert out["retired_leak_count"] == 0


def test_retired_leak_count_counts_every_non_current_item():
    """非现行文档被召回 = 硬失败，且**逐条**计数，不是"有没有"的布尔。

    布尔值会让人以为"漏一条和漏十条一样严重"，而实际排查时条数决定优先级。
    """
    retrieved = {
        "a": [_item("旧版", "住宿 500 元"), _item("旧版", "重复出现")],
        "b": [_item("旧版", "年假 3 天")],
    }
    out = metrics.evaluate(TWO_CASES, retrieved, k=5, non_current_docs={"旧版"})

    assert out["retired_leak_count"] == 3
    assert {l["id"] for l in out["retired_leaks"]} == {"a", "b"}


def test_misses_report_top_docs_for_manual_review():
    """未命中时要带上前几名是什么文档，否则人工复核还得重跑一遍检索。"""
    out = metrics.evaluate(
        [_case("a", "加班费怎么算")],
        {"a": [_item("考勤制度", "婚假 3 天"), _item("报销办法", "差旅住宿")]},
        k=5,
    )
    miss = out["misses"][0]

    assert miss["id"] == "a"
    assert miss["top_docs"] == ["考勤制度", "报销办法"]


def test_quote_found_returns_none_for_empty_quote():
    """空 quote 不该"命中第一条"—— 那是标注写漏了，不是命中。"""
    assert metrics.quote_found([_item("X", "任何内容")], "") is None
    assert metrics.quote_found([_item("X", "任何内容")], "  ，。 ") is None
