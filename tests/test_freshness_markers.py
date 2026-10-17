"""时效标记的入口与删除时的指针清理。

两件事都属于"没有它们，时效字段就是摆设"：

  · 没有任何路径能把文档标成废止/被取代 → 功能在生产上不可达；
  · 删掉新版不清指针 → 旧版静默隐身（见 `document_repository.delete` 的说明）。

本任务刻意**不开 HTTP 接口**：接口要配权限判定、前端和误操作保护，那是独立的一小步；
评测 harness 与后续运维脚本直接走仓储就够。所以这里测的是仓储层契约。
"""

from datetime import datetime

import pytest

from app.models import KnowledgeBase
from app.models.document import STATUS_COMPLETED, Document, is_current
from app.models.document_chunk import DocumentChunk
from app.repositories import document_chunk_repository, document_repository


def _seed(session_factory):
    """一份现行版 + 一份被它取代的旧版，各带一个内容相同的块。"""
    with session_factory() as db:
        kb = KnowledgeBase(name="制度库", owner_id=1, is_public=True)
        db.add(kb)
        db.flush()
        current = Document(
            knowledge_base_id=kb.id, uploader_id=1, filename="差旅办法-2024.txt",
            stored_name="u24.txt", file_path="/tmp/u24.txt", file_type="txt",
            file_size=1, status=STATUS_COMPLETED,
        )
        old = Document(
            knowledge_base_id=kb.id, uploader_id=1, filename="差旅办法-2023.txt",
            stored_name="u23.txt", file_path="/tmp/u23.txt", file_type="txt",
            file_size=1, status=STATUS_COMPLETED,
        )
        db.add_all([current, old])
        db.flush()
        old.superseded_by_id = current.id
        db.add_all([
            DocumentChunk(document_id=current.id, chunk_index=0, page_number=None,
                          content="住宿标准 ISO27001 附录", char_count=14),
            DocumentChunk(document_id=old.id, chunk_index=0, page_number=None,
                          content="住宿标准 ISO27001 附录", char_count=14),
        ])
        db.commit()
        return {"kb_id": kb.id, "current_id": current.id, "old_id": old.id}


# ==================== 标记入口 ====================


def test_mark_superseded_makes_the_old_one_non_current(session_factory):
    ids = _seed(session_factory)
    with session_factory() as db:
        document_repository.mark_superseded(db, old_id=ids["old_id"], by_id=ids["current_id"])
        db.commit()
        old = db.get(Document, ids["old_id"])

    assert old.superseded_by_id == ids["current_id"]
    assert is_current(old) is False
    assert is_current(db.get(Document, ids["current_id"])) is True


def test_mark_retired_makes_document_non_current(session_factory):
    ids = _seed(session_factory)
    with session_factory() as db:
        document_repository.mark_retired(
            db, document_id=ids["current_id"], when=datetime(2026, 1, 1)
        )
        db.commit()
        doc = db.get(Document, ids["current_id"])

    assert doc.retired_at == datetime(2026, 1, 1)
    assert is_current(doc) is False


def test_repository_does_not_commit(session_factory):
    """只 flush 不 commit —— 全项目约定：事务边界归 service 层。

    这条不是形式主义：如果仓储偷偷 commit，调用方就无法把"标废止"和"写审计"
    放进同一个事务，中途失败会留下标了废止但没有审计记录的半截状态。
    """
    ids = _seed(session_factory)
    with session_factory() as db:
        document_repository.mark_retired(db, document_id=ids["current_id"], when=datetime(2026, 1, 1))
        db.rollback()
        doc = db.get(Document, ids["current_id"])

    assert doc.retired_at is None, "回滚后标记必须消失，说明 commit 不在仓储里"


@pytest.mark.parametrize(
    "kwargs,why",
    [
        ({"old_id": 1, "by_id": 1}, "自引用会让这份文档永久不现行"),
        ({"old_id": 1, "by_id": 999999}, "指向不存在的取代者会造出悬空指针"),
        ({"old_id": 999999, "by_id": 1}, "被标记的文档本身不存在"),
    ],
)
def test_mark_superseded_rejects_nonsense(session_factory, kwargs, why):
    """坏输入必须当场炸，不能写进库。

    用 ValueError 而不是 AppException：这是**调用方写错了代码**，不是用户请求非法，
    它不该变成一句返回给前端的人话。
    """
    _seed(session_factory)
    with session_factory() as db:
        with pytest.raises(ValueError):
            document_repository.mark_superseded(db, **kwargs)


# ==================== 删除新版必须清指针 ====================


def test_deleting_the_successor_makes_the_old_document_current_again(session_factory):
    """删掉新版 → 旧版必须重新可用。

    模型上写了 `ondelete="SET NULL"`，但那**只对真执行外键的引擎有效**：
    测试库（SQLite）没开 PRAGMA foreign_keys，于是删掉新版后旧版的指针悬空，
    `is_current()` 见非空即判"不现行" —— 旧版会永久隐身，而且没有日志、
    没有计数、检索结果只是安静地少了一条。跨引擎行为不一致是这里最贵的坑，
    所以删除路径显式清指针，数据库约束只当非 ORM 写入的兜底。
    """
    ids = _seed(session_factory)
    with session_factory() as db:
        victim = db.get(Document, ids["current_id"])
        document_repository.delete(db, victim)
        db.commit()

        old = db.get(Document, ids["old_id"])
        assert old.superseded_by_id is None, "指针没清，旧版还指向一个已经不存在的 id"
        assert is_current(old) is True

        rows = document_chunk_repository.search_by_keywords(
            db, ["ISO27001"], [ids["kb_id"]], limit=20
        )
    assert {chunk.document_id for chunk, _ in rows} == {ids["old_id"]}, (
        "旧版没被重新召回 —— 用户会以为这份制度整个消失了"
    )


def test_deleting_an_unreferenced_document_touches_nothing(session_factory):
    """没有指针指向它时，清理语句不该误伤别的文档。"""
    ids = _seed(session_factory)
    with session_factory() as db:
        document_repository.delete(db, db.get(Document, ids["old_id"]))
        db.commit()
        current = db.get(Document, ids["current_id"])

    assert is_current(current) is True
    assert current.superseded_by_id is None
