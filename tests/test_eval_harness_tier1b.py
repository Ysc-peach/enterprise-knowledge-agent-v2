"""Tier 1b（真向量路）的测试。

需要真 Milvus / 真 embedding 的部分**不在这里跑** —— 这里测的是三件
"不接网络也必须成立"的事，它们恰好是跑真库时最容易出事的地方：

  1. **隔离**：评测的 chunk_id 从 1 开始（内存 SQLite 自己发的），
     和共享集合里的真实 id 必然撞 —— 撞了就是"评测覆盖掉生产向量"。
  2. **跳过语义**：没有 key / Milvus 不在时必须是 `skipped` + 指标 None，
     不能返回 0（spec 错误处理矩阵第一条）。
  3. **口径自报**：结果里必须带着"关键词路走的是 SQLite 的 LIKE 分支，
     不是 MySQL ngram FULLTEXT"这句话 —— 不然报告会把"混合检索 recall"写过头。
"""

import pytest
from sqlalchemy import select

from app.config import settings
from app.models import DocumentChunk, KnowledgeBase
from app.rag import vector_store
from evaluation import harness


@pytest.fixture
def seeded():
    """建库 + 灌语料（纯 SQLite，不碰 Milvus、不花钱）。"""
    factory = harness.build_session_factory()
    harness.ingest(factory)
    return factory


# ==================== 1. 隔离 ====================


def test_eval_collection_name_is_not_the_production_one():
    """评测集合必须与生产集合**不同名**。

    同名会怎样：评测的 chunk_id 从 1 开始，生产库里 id=1 的向量属于某份真实文档 ——
    upsert 按主键覆盖，于是"跑一次评测"= 悄悄改掉生产数据。
    """
    assert harness.EVAL_COLLECTION != settings.MILVUS_COLLECTION
    assert "eval" in harness.EVAL_COLLECTION


def test_embed_corpus_writes_into_the_eval_collection_only(seeded, monkeypatch):
    """灌向量时读到的 collection 名必须是评测集合，且一个块一条、id 与库内一致。"""
    seen: dict = {"collection": None, "rows": []}

    def fake_ensure(collection):
        seen["collection"] = collection

    monkeypatch.setattr(harness.vector_store, "ensure_collection", lambda: fake_ensure(
        settings.MILVUS_COLLECTION))
    with monkeypatch.context() as m:
        m.setattr(settings, "MILVUS_COLLECTION", harness.EVAL_COLLECTION)
        m.setattr(harness.vector_store, "ensure_collection",
                  lambda: fake_ensure(settings.MILVUS_COLLECTION))
        m.setattr(harness.vector_store, "delete_by_kb", lambda kb: 0)
        m.setattr(harness.embedding, "embed_texts",
                  lambda texts: [[0.1] * settings.EMBEDDING_DIM for _ in texts])
        m.setattr(harness.vector_store, "upsert", lambda rows: seen["rows"].extend(rows) or len(rows))
        written = harness.embed_corpus(seeded)

    assert seen["collection"] == harness.EVAL_COLLECTION, "写进了生产集合"
    assert written == len(seen["rows"]) > 0

    with seeded() as db:
        chunks = list(db.scalars(select(DocumentChunk)))
    assert {r.chunk_id for r in seen["rows"]} == {c.id for c in chunks}, (
        "向量主键与库内 chunk 不一致 —— 检索命中后回库取正文会取错或取不到"
    )


def test_embed_rows_carry_the_right_kb_doc_and_page(seeded, monkeypatch):
    """kb_id / document_id / page_number 必须原样带上：权限过滤与引用展示都靠它们。

    页码这一项在本语料里**全是 None**（都是 .md，没有页的概念），所以这里断言的是
    "None 被原样带过去、没被换成 0" —— 用 0 当哨兵会和"第 0 页"混淆，
    这条在 `vector_store.upsert` 的注释里也写过。
    """
    rows: list = []
    with seeded() as db:
        kb_id = db.scalar(select(KnowledgeBase.id))
        chunk_doc = dict(db.execute(
            select(DocumentChunk.id, DocumentChunk.document_id)
        ).all())
        assert chunk_doc, "语料没切出块来"

    def capture(to_write):
        rows.extend(to_write)
        return len(to_write)

    with monkeypatch.context() as m:
        m.setattr(settings, "MILVUS_COLLECTION", harness.EVAL_COLLECTION)
        m.setattr(harness.vector_store, "ensure_collection", lambda: None)
        m.setattr(harness.vector_store, "delete_by_kb", lambda kb: 0)
        m.setattr(harness.vector_store, "flush", lambda: True)
        m.setattr(harness.embedding, "embed_texts",
                  lambda texts: [[0.1] * settings.EMBEDDING_DIM for _ in texts])
        m.setattr(harness.vector_store, "upsert", capture)
        harness.embed_corpus(seeded)

    assert rows, "一条都没写"
    assert {r.knowledge_base_id for r in rows} == {kb_id}, "评测语料只该有一个库"
    assert {r.document_id for r in rows} == set(chunk_doc.values())
    assert all(r.page_number is None for r in rows), "全 .md 语料不该冒出页码"


# ==================== 2. 跳过语义 ====================


def test_run_tier1b_skips_without_an_embedding_key(monkeypatch):
    """没 key → skipped + 指标 None。给 0 会让"没测"看起来像"检索很差"。"""
    monkeypatch.setattr(settings, "EMBEDDING_API_KEY", "")
    out = harness.run_tier1b()
    assert out["skipped"], out
    assert out["recall_at_k"] is None and out["mrr"] is None


def test_run_tier1b_skips_when_milvus_is_unreachable(monkeypatch):
    """Milvus 不在 → 同样是 skipped，而不是抛异常把整个报告带崩。"""
    from app.core.exceptions import AppException
    from app.core.response import ErrorCode

    def boom():
        raise AppException(ErrorCode.MILVUS_ERROR, "向量服务暂时不可用，请稍后重试")

    monkeypatch.setattr(settings, "EMBEDDING_API_KEY", "test-key")
    monkeypatch.setattr(harness.vector_store, "ensure_collection", boom)
    out = harness.run_tier1b()
    assert out["skipped"], out
    assert "Milvus" in out["skipped"] or "向量" in out["skipped"]


def test_retrieval_also_runs_against_the_eval_collection(monkeypatch):
    """🔴 隔离必须覆盖**读路径**，不只是写。

    这条是被真库跑出来的 bug 逼出来的：`embed_corpus` 在 `_eval_collection()` 里写，
    但 `run_tier1b` 取结果时忘了套同一层 —— 于是四臂查的是生产集合（空的），
    `vector` 臂 recall 全 0，而 hybrid 臂靠关键词路拿到 1.0，
    看起来像"向量路没用"，实际是查错了库。单元测试抓不到，因为它把 search 整个替掉了。
    """
    seen: list = []

    def fake_search(db, user, query, kb_ids=None, top_k=None, rerank=False):
        seen.append(settings.MILVUS_COLLECTION)
        return {"results": [], "searched_kb_ids": [1], "reranked": False,
                "skipped_orphans": 0, "dropped_non_current": 0}

    with monkeypatch.context() as m:
        m.setattr(settings, "EMBEDDING_API_KEY", "test-key")
        m.setattr(harness, "embed_corpus", lambda factory: 42)
        m.setattr(harness.vector_service, "search", fake_search)
        out = harness.run_tier1b()

    assert out["skipped"] is None
    assert seen, "一次检索都没发生"
    assert set(seen) == {harness.EVAL_COLLECTION}, (
        f"有臂查了别的集合：{sorted(set(seen))}"
    )


def test_recall_by_k_is_monotonic_and_reported(monkeypatch):
    """`recall@1 ≤ recall@3 ≤ recall@5` —— 这条不变量抓的是"名次深度算错了"。

    结果已按名次排序，放宽 k 只会多容纳候选，不可能让命中变少。
    真出现倒挂，说明 `evaluate` 或这里的截断写反了（比如按分数重排了一次）。
    """
    def fake_search(db, user, query, kb_ids=None, top_k=None, rerank=False):
        # 造一个"正确答案排在第 2 名"的检索结果：recall@1 必须低于 recall@3
        return {
            "results": [
                {"content": "无关内容", "document_name": "噪声.md", "chunk_id": 1},
                {"content": "住宿标准：经理级 800 元/晚", "document_name": "差旅.md", "chunk_id": 2},
            ],
            "searched_kb_ids": [1], "reranked": False,
            "skipped_orphans": 0, "dropped_non_current": 0,
        }

    with monkeypatch.context() as m:
        m.setattr(settings, "EMBEDDING_API_KEY", "test-key")
        m.setattr(harness, "embed_corpus", lambda factory: 42)
        m.setattr(harness.vector_service, "search", fake_search)
        out = harness.run_tier1b(k=5)

    for name, arm in out["arms"].items():
        by_k = arm["recall_by_k"]
        assert {"1", "3", "5"} <= set(by_k), f"{name} 少了名次深度：{by_k}"
        assert by_k["1"] <= by_k["3"] <= by_k["5"], f"{name} 的名次深度倒挂：{by_k}"
    assert out["arms"]["vector"]["recall_by_k"]["1"] == 0.0, (
        "正确块全在第 2 名时 recall@1 就该是 0 —— 不是 0 说明 k 没起作用"
    )
    # 替身对每条用例都返回同样两块，所以只有 exp-001 的 quote 能命中：
    # 放宽名次深度把它从 0 捞回来（0.0 → 1/38），这才是 k 生效的证据。
    assert out["arms"]["vector"]["recall_by_k"]["3"] > out["arms"]["vector"]["recall_by_k"]["1"]


# ==================== 3. 口径自报 ====================


def test_result_states_which_paths_were_actually_measured(monkeypatch, seeded):
    """结果要自己说清"这次量的是什么"，不能只留一个 recall 数字。

    三个必须出现在返回里的自报字段：走没走真向量、关键词路是哪条分支、
    语料与集合名。缺任何一个，数字都会被读得比实际更大。
    """
    calls: list = []

    def fake_search(db, user, query, kb_ids=None, top_k=None, rerank=False):
        calls.append({"query": query, "rerank": rerank, "hybrid": settings.RAG_HYBRID_ENABLED})
        return {"results": [], "searched_kb_ids": [1], "reranked": False,
                "skipped_orphans": 0, "dropped_non_current": 0}

    with monkeypatch.context() as m:
        m.setattr(settings, "EMBEDDING_API_KEY", "test-key")
        m.setattr(harness, "embed_corpus", lambda factory: 42)
        m.setattr(harness.vector_store, "ensure_collection", lambda: None)
        m.setattr(harness.vector_store, "delete_by_kb", lambda kb: 0)
        m.setattr(harness.vector_service, "search", fake_search)
        out = harness.run_tier1b()

    assert out["skipped"] is None
    assert out["engine"]["vector_path"] == "real milvus"
    # 口径断言按**内容**而不是逐字相等：这条要抓的是"SQLite 那一轮不许声称走过全文检索"，
    # 逐字钉死标签字符串的话，改一个字就要来改测试，而真正的性质（哪条分支）没被盯住。
    assert out["engine"]["backend"] == "sqlite"
    assert "LIKE" in out["engine"]["keyword_path"]
    assert "FULLTEXT" not in out["engine"]["keyword_path"]
    assert out["engine"]["database"]
    assert out["engine"]["collection"] == harness.EVAL_COLLECTION
    assert {c["rerank"] for c in calls} == {False, True}, "重排开/关两臂必须都跑"
    # samples 是 {"graded":…, "refusal":…}（判命中的条数 / 该拒答的条数），不是一个数
    assert sum(out["samples"].values()) > 0
    assert set(out["arms"]) == {"vector", "vector+rerank", "hybrid", "hybrid+rerank"}
