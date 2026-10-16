"""关键词路必须只召回**现行**文档的块 —— 两条分支都要，而且不能只有真 MySQL 才验得到。

为什么用"编译 SQL 文本断言"而不只跑行为用例：FULLTEXT 分支需要真实 MySQL + ngram 索引，
而 `tests/test_mysql_hybrid.py` 默认 skip —— 也就是说 MySQL 分支上的任何过滤条件，
在默认套件里其实没有任何东西守着。把"谓词在不在"做成纯编译断言之后，
这一格的红绿就不再依赖那台库。（口径来自本项目已经吃过的那次教训：
LIKE 与 FULLTEXT 两条分支的 `hit_count` 过滤当初就不一致。）

需要往私有名字里伸手是有意的：`_statement_like` / `_statement_mysql` 只负责构造语句，
把它们单独暴露出来正是为了能在没有库的情况下断言，而不是又写一条要连真库的用例。
"""

import pytest
from sqlalchemy.dialects import mysql, sqlite

from app.models import KnowledgeBase
from app.models.document import Document, STATUS_COMPLETED
from app.models.document_chunk import DocumentChunk
from app.repositories import document_chunk_repository as repo


def _sql_of(builder, dialect_factory):
    """把语句构造器跑一遍，只取 SQL 文本，不执行。"""
    built = builder(["ISO27001"], [1], 20)
    stmt = built[0] if isinstance(built, tuple) else built
    return str(stmt.compile(dialect=dialect_factory()))


@pytest.mark.parametrize(
    "branch_name,dialect_factory,builder",
    [
        ("LIKE 分支", sqlite.dialect, repo._statement_like),
        ("FULLTEXT 分支", mysql.dialect, repo._statement_mysql),
    ],
    ids=["like", "fulltext"],
)
def test_both_branches_carry_the_freshness_predicate(branch_name, dialect_factory, builder):
    sql = _sql_of(builder, dialect_factory)
    assert "superseded_by_id IS NULL" in sql, f"{branch_name} 没过滤被取代的文档"
    assert "retired_at IS NULL" in sql, f"{branch_name} 没过滤已废止的文档"


@pytest.mark.parametrize(
    "branch_name,builder",
    [("LIKE 分支", repo._statement_like), ("FULLTEXT 分支", repo._statement_mysql)],
    ids=["like", "fulltext"],
)
def test_both_branches_still_carry_the_status_predicate(branch_name, builder):
    """时效不能顺手把既有的"只认 completed"口径挤掉 —— 两个是不同的失效原因。"""
    sql = _sql_of(builder, sqlite.dialect)
    assert "status = " in sql, f"{branch_name} 丢了 completed 过滤"


# ==================== 行为：真在 SQLite 上跑一遍 LIKE 分支 ====================


def _seed(session_factory, keyword_text):
    """建一个库 + 一份现行文档 + 一份被它取代的旧文档，两份正文都含同一个词。"""
    with session_factory() as db:
        kb = KnowledgeBase(name="制度库", owner_id=1, is_public=True)
        db.add(kb)
        db.flush()

        current = Document(
            knowledge_base_id=kb.id, uploader_id=1, filename="差旅办法-2024.txt",
            stored_name="uuid-new.txt", file_path="/tmp/uuid-new.txt", file_type="txt",
            file_size=10, status=STATUS_COMPLETED,
        )
        old = Document(
            knowledge_base_id=kb.id, uploader_id=1, filename="差旅办法-2023.txt",
            stored_name="uuid-old.txt", file_path="/tmp/uuid-old.txt", file_type="txt",
            file_size=10, status=STATUS_COMPLETED,
        )
        db.add_all([current, old])
        db.flush()
        old.superseded_by_id = current.id      # 旧版被新版取代

        db.add_all([
            DocumentChunk(document_id=current.id, chunk_index=0, page_number=None,
                          content=keyword_text, char_count=len(keyword_text)),
            DocumentChunk(document_id=old.id, chunk_index=0, page_number=None,
                          content=keyword_text, char_count=len(keyword_text)),
        ])
        db.commit()
        return {"current_id": current.id, "old_id": old.id, "kb_id": kb.id}


def test_superseded_document_chunks_are_not_recalled(session_factory):
    """被取代的旧版即使命中关键词，也不该进候选 —— 它会把三年前的额度端给用户。"""
    ids = _seed(session_factory, "住宿标准：经理 800 元/晚，见 ISO27001 附录")
    with session_factory() as db:
        rows = repo.search_by_keywords(db, ["ISO27001"], [ids["kb_id"]], limit=20)
    got = {chunk.document_id for chunk, _ in rows}

    assert got == {ids["current_id"]}, f"只该召回现行那份，实际召回了 {got}"


def test_retired_document_chunks_are_not_recalled(session_factory):
    """已废止（没有后继版本）同样不召回 —— 废止不等于"还没更新"。"""
    from datetime import datetime

    ids = _seed(session_factory, "礼品卡规则见 ISO27001 附录")
    with session_factory() as db:
        # 旧那份已经是"被取代"状态；把现行这份也废止掉 → 库里没有任何可信版本
        db.get(Document, ids["current_id"]).retired_at = datetime(2026, 1, 1)
        db.commit()
        rows = repo.search_by_keywords(db, ["ISO27001"], [ids["kb_id"]], limit=20)

    assert rows == [], f"两份都不可信了，不该有任何召回：{rows}"
