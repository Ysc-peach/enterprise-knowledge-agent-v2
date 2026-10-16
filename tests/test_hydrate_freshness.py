"""`_hydrate` 必须以 MySQL 为唯一权威，并把非现行文档的命中挡掉。

这一层是向量路唯一的"回库复核"机会：Milvus 里那份 `knowledge_base_id` 是写入时的
副本，会漂移；而它最终会进 `messages.sources`，成为撤权后回放脱敏的**唯一判据**。
所以这里不只要加时效过滤，还要顺手把权威收回 MySQL —— 两件事共用同一个落点。

不碰 Milvus：`_hydrate` 的输入就是一批 `SearchHit`，可以直接构造，因此这些用例
在 SQLite 上就能跑，不需要向量库。
"""

from datetime import date, datetime

from app.models import KnowledgeBase
from app.models.document import STATUS_COMPLETED, Document
from app.models.document_chunk import DocumentChunk
from app.rag import vector_store
from app.services import vector_service


def _seed(session_factory, **doc_kw):
    """建 库 + 一份 completed 文档 + 一个块。返回三个 id。"""
    with session_factory() as db:
        kb = KnowledgeBase(name="制度库", owner_id=1, is_public=True)
        db.add(kb)
        db.flush()
        doc = Document(
            knowledge_base_id=kb.id, uploader_id=1, filename="差旅办法.txt",
            stored_name="u.txt", file_path="/tmp/u.txt", file_type="txt",
            file_size=1, status=STATUS_COMPLETED, **doc_kw,
        )
        db.add(doc)
        db.flush()
        chunk = DocumentChunk(
            document_id=doc.id, chunk_index=0, page_number=3,
            content="住宿标准 800 元/晚", char_count=12,
        )
        db.add(chunk)
        db.commit()
        return {"kb_id": kb.id, "doc_id": doc.id, "chunk_id": chunk.id}


def _hit(ids, kb_id=None):
    return vector_store.SearchHit(
        chunk_id=ids["chunk_id"], document_id=ids["doc_id"],
        knowledge_base_id=kb_id if kb_id is not None else ids["kb_id"],
        page_number=3, score=0.91,
    )


def test_kb_id_comes_from_mysql_not_from_the_milvus_copy(session_factory):
    """Milvus 那份 kb_id 说是 999 也不算数 —— 权限判据只认 MySQL。

    这条断言的是**权威归属**，不是"值对不对"：将来谁把文档在库间移动、或者
    向量库重建时漏了同步，副本就会和 MySQL 不一致；而 sources 里的 kb_id
    是撤权回放脱敏唯一的依据，判据错一份就等于漏脱敏。
    """
    ids = _seed(session_factory)
    with session_factory() as db:
        results, skipped, dropped = vector_service._hydrate(db, [_hit(ids, kb_id=999)])

    assert skipped == 0 and dropped == 0
    assert len(results) == 1
    assert results[0]["knowledge_base_id"] == ids["kb_id"], (
        "还在用 Milvus 副本当权威 —— 那份拷贝会漂移"
    )


def test_missing_document_row_counts_as_orphan_and_leaks_no_content(session_factory):
    """块还在、文档行没了 = 同一种孤儿，不该带着正文返回、更不该不进计数。

    改之前这里是 `doc_map.get(...)` 拿到 None 就继续往下走，用
    `"(文档已删除)"` 当文件名把正文照原样返回，`skipped` 也不加 ——
    于是"检索结果被吃掉几条"这件事在孤儿之外又多了一个不报错的来源。
    """
    ids = _seed(session_factory)
    ghost_hit = vector_store.SearchHit(
        chunk_id=ids["chunk_id"], document_id=999999,
        knowledge_base_id=ids["kb_id"], page_number=3, score=0.8,
    )
    with session_factory() as db:
        results, skipped, dropped = vector_service._hydrate(db, [ghost_hit])

    assert results == [], f"文档行都取不到，不该返回正文：{results}"
    assert skipped == 1, "这种情形必须计入孤儿数，否则 top_k 被白占却看不出来"
    assert dropped == 0


def test_superseded_document_hit_is_dropped(session_factory):
    ids = _seed(session_factory)
    with session_factory() as db:
        db.get(Document, ids["doc_id"]).superseded_by_id = 12345
        db.commit()
        results, skipped, dropped = vector_service._hydrate(db, [_hit(ids)])

    assert results == [], "被取代的旧版不该进结果"
    assert dropped == 1, "要单独计数，它和孤儿是两回事"
    assert skipped == 0


def test_retired_document_hit_is_dropped(session_factory):
    ids = _seed(session_factory)
    with session_factory() as db:
        db.get(Document, ids["doc_id"]).retired_at = datetime(2026, 1, 1)
        db.commit()
        results, skipped, dropped = vector_service._hydrate(db, [_hit(ids)])

    assert results == [] and dropped == 1 and skipped == 0


def test_current_hit_carries_the_freshness_fields(session_factory):
    """现行那条要带出凭证字段给引用列表用，否则答案里写不出"依据哪一版"。"""
    ids = _seed(session_factory, effective_date=date(2024, 3, 1), version_tag="2024修订")
    with session_factory() as db:
        results, skipped, dropped = vector_service._hydrate(db, [_hit(ids)])

    assert (skipped, dropped) == (0, 0)
    assert len(results) == 1
    assert results[0]["effective_date"] == date(2024, 3, 1)
    assert results[0]["version_tag"] == "2024修订"


def test_empty_hits_returns_the_three_tuple(session_factory):
    """空输入也要返回同构的三元组 —— 调用方是无条件解包三个值的。"""
    with session_factory() as db:
        assert vector_service._hydrate(db, []) == ([], 0, 0)
