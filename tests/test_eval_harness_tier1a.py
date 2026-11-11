"""Tier 1a 执行器（SQLite + 关键词路）的行为守卫。

这些用例**不追求高分**，追求的是"这套评测没有骗人"：
样本数对不对、门禁是不是真的在挡东西、跑两次结果是否一致。

recall@5 在 Tier 1a 上接近满分是**预期的**，别把它当成检索能力的证据：
这一档只跑关键词路（LIKE 子串匹配），而标注的证据文本本来就是从语料里抄出来的
独特句子。真正的难度在 Tier 1b（真向量 + 竞争文档）和 Tier 2（引用正确率、
拒答、注入劫持）。这里断言的是下界，不是成绩。
"""

from sqlalchemy import func, select

from app.models import User
from app.models.document import Document, current_document_condition
from app.models.document_chunk import DocumentChunk
from evaluation import dataset, harness


def test_tier1a_reports_measurable_numbers():
    out = harness.run_tier1a(dataset.suite("policy"), k=5)

    assert out["samples"]["graded"] >= 10, "有期望证据的用例太少，指标没有意义"
    assert out["samples"]["refusal"] >= 3, "该拒答的用例太少，拒答能力等于没测"
    assert out["recall_at_k"] is not None and out["recall_at_k"] > 0.8
    assert out["mrr"] is not None and out["mrr"] > 0.8, (
        "MRR 掉到 0.8 以下说明命中普遍排在很后面，用户实际看不到"
    )


def test_tier1a_has_zero_retired_leaks():
    """🔴 唯一的硬门禁：非现行文档一条都不许被召回。

    差一条都不行 —— 这不是"质量好不好"，是"有没有把废止文件当现行端给用户"。
    """
    out = harness.run_tier1a(dataset.suite("policy"), k=5)

    assert out["retired_leak_count"] == 0, (
        f"非现行文档被召回了：{out['retired_leaks']}"
    )


def test_retired_documents_are_actually_present_and_chunked():
    """上一条门禁的**非空转证明**：库里真的有那些文档、真的有切块。

    没有这条，"泄漏 0"可能只是因为语料没灌进去、或者时效标记根本没打上 ——
    一个永远为真的断言和没有断言是一回事。
    """
    policy = dataset.suite("policy")
    session_factory = harness.build_session_factory()
    doc_ids = harness.ingest(session_factory, policy)

    assert len(doc_ids) == len(policy.corpus_names()), "语料没全部灌进去"
    with session_factory() as db:
        # 用 `~current_document_condition()` 而不是手抄一遍反条件：
        # 判据只有一个定义源，将来加第三种失效形态时这里会自动跟上。
        non_current = list(db.scalars(
            select(Document).where(~current_document_condition())
        ))
        # 名字集合从注册表的时效设定推导，不写死：写死"2"的那版在语料扩容后
        # 立刻变成一条**误报**的守卫（它报"标记没打上"，实际是标记多打了两个）。
        # 比的是**名字**而不是只有数量 —— 数量相等只说明"打了同样多个标记"，
        # 而泄漏门禁数的是 `document_name in non_current_docs` 这个字符串比较：
        # 两边差一个 `.md` 后缀时数量照样相等、计数却恒为 0。
        # 下限仍然显式要求 >= 2 —— 那才是这条用例真正要防的"泄漏 0 是空转"。
        assert {d.filename for d in non_current} == set(policy.non_current_docs), (
            f"库里的非现行文档 {sorted(d.filename for d in non_current)} 与注册表自述的"
            f"{sorted(policy.non_current_docs)} 对不上 —— 标记漏打了、打错了、"
            "或者两边字符串根本不同形（后者会让上面那条泄漏门禁静默空转）"
        )
        assert len(non_current) >= 2, (
            "非现行文档少于 2 份（1 被取代 + 1 废止），'泄漏 0'就是空转"
        )
        chunked = db.scalar(
            select(func.count(DocumentChunk.id)).where(
                DocumentChunk.document_id.in_([d.id for d in non_current])
            )
        )
    assert chunked >= 2, "非现行文档没有切块，检索根本命中不到它们 —— 门禁同样是空转"


def test_tier1a_result_names_the_suite_it_measured():
    """🔴 结果必须自报套件名。

    跨套件报告把好几个套件的数字并排放在同一张表上，而"这个 1.0 是哪套语料的"
    没有这一行就答不出来 —— 数字脱离语料就没有口径（`harness.run_tier1a` 的
    docstring 写的正是这件事）。这里按**内容**断言：字段必须在、值必须是那一套的名字，
    不锁它由哪一行代码写进去。
    """
    out = harness.run_tier1a(dataset.suite("policy"), k=5)

    assert out["suite"] == "policy"
    assert out["corpus_docs"] == len(dataset.suite("policy").corpus_names())


def test_tier1a_is_deterministic():
    """同一份语料跑两次必须给同样的数。

    不一致通常来自两处：排序缺确定次键，或者 ingest 顺序影响了 id 分配。
    评测不可重放的话，报告里的数字就没有可比性。
    """
    first = harness.run_tier1a(dataset.suite("policy"), k=5)
    second = harness.run_tier1a(dataset.suite("policy"), k=5)

    assert first["recall_at_k"] == second["recall_at_k"]
    assert first["mrr"] == second["mrr"]
    assert [m["id"] for m in first["misses"]] == [m["id"] for m in second["misses"]]


def test_tier1a_covers_every_graded_category():
    """每个有期望证据的类别都要真的出现在结果里 —— 少一类就是那一类没测。"""
    out = harness.run_tier1a(dataset.suite("policy"), k=5)
    expected_categories = {
        c["category"] for c in dataset.suite("policy").cases() if c.get("expect")
    }

    assert set(out["per_category"]) == expected_categories, (
        f"报告里有 {set(out['per_category'])}，语料里却是 {expected_categories}"
    )


def test_vector_path_hit_on_retired_document_is_still_dropped():
    """🔴 向量库里留着废止文档的向量时，结果里也不许出现它。

    为什么单独写这一条：Tier 1a 只走关键词路，而关键词路在 SQL 层就过滤了非现行 ——
    于是 `_hydrate` 那一层的时效复核在本档评测里**根本没有被经过**。
    （实测：把 `_hydrate` 的 `is_current` 判断删掉，这个文件里一条用例都不会红。）
    而向量路恰恰是最需要它的地方：删文档会同步删向量，但"标废止"不会 ——
    向量还在库里，照样命中。所以这里直接伪造一条向量命中，把那一层真正跑起来。
    不需要 Milvus：伪造的是 `vector_store.search` 的返回值。
    """
    from unittest.mock import patch

    from app.config import settings
    from app.rag import embedding, vector_store
    from app.services import vector_service

    session_factory = harness.build_session_factory()
    doc_ids = harness.ingest(session_factory, dataset.suite("policy"))
    retired_id = doc_ids["gift-card-retired"]

    with session_factory() as db:
        from app.models.document_chunk import DocumentChunk
        from app.repositories import document_repository

        chunk = db.scalars(
            select(DocumentChunk).where(DocumentChunk.document_id == retired_id)
        ).first()
        assert chunk is not None, "废止文档没有切块，这条用例就成了空转"
        retired_doc = document_repository.get_by_id(db, retired_id)
        user = db.scalar(select(User).where(User.username == harness.EVAL_USERNAME))
        fake_hit = vector_store.SearchHit(
            chunk_id=chunk.id, document_id=retired_id,
            knowledge_base_id=retired_doc.knowledge_base_id, page_number=None, score=0.99,
        )
        with (
            patch.object(embedding, "embed_query", lambda q: [0.0] * settings.EMBEDDING_DIM),
            patch.object(vector_store, "search", lambda vec, scope, limit: [fake_hit]),
        ):
            out = vector_service.search(
                db, user, "礼品卡过期还能兑换吗", top_k=5, rerank=False
            )

    names = [r["document_name"] for r in out["results"]]
    # 断言的是"那份废止文档没出现在结果里"，不是"结果为空"：
    # 扩容后"礼品卡过期还能兑换吗"在关键词路会命中《业务招待费管理办法》里的
    # "礼品标准 / 赠送客户的单件礼品" —— 那是**现行**文档，出现完全正确。
    # 写成 `results == []` 等于偷偷假设"全库只有这一份文档沾得上这个词"，
    # 语料一长大就误报（实测就是这样红的）。
    assert "gift-card-retired.md" not in names, (
        f"废止文档从向量路漏出来了 —— _hydrate 那层没挡住：{names}"
    )
    assert out["dropped_non_current"] == 1, (
        "挡住了但不计数，用户只会看到'没找到'，而实际是库里有一份但不可信"
    )
