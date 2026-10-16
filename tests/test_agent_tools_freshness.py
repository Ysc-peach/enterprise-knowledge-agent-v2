"""Agent 的文档工具：显式点名可以读旧版，但必须被标注；清单不许把失效文档混得跟现行一样。

这条语义和检索侧相反，是刻意的区分：

  · **自动检索**（search_knowledge / /api/search / /chat）命中非现行文档 = 错，必须挡掉；
  · **用户点名**（"总结一下 2023 那版差旅办法"、"对比新旧两版"）读到旧版 = 对的，
    挡掉只会让用户觉得系统听不懂他在说什么。

所以点名这条路的正确做法不是过滤，而是**带出标记**，让生成时能说清
"你点的这份已被 X 取代"。标记躺在 dict 里没人读等于没做，
所以这里同时验 `build_context` 有没有把它渲染进上下文。
"""

from datetime import date, datetime

from app.agent import tools
from app.models import KnowledgeBase, User
from app.models.document import STATUS_COMPLETED, Document
from app.models.document_chunk import DocumentChunk
from app.rag import prompt


def _seed_two_versions(session_factory, admin_id):
    """建一份现行版 + 一份被它取代的旧版。

    ⚠️ 刻意让**旧版更晚创建**：这样"按 created_at 倒序挑"会挑到旧版，
    只有真的按"现行优先"排序才能通过 —— 否则这条用例是在测一个不存在的性质。
    """
    with session_factory() as db:
        kb = KnowledgeBase(name="制度库", owner_id=admin_id, is_public=True)
        db.add(kb)
        db.flush()

        current = Document(
            knowledge_base_id=kb.id, uploader_id=admin_id, filename="差旅办法-2024.txt",
            stored_name="u2024.txt", file_path="/tmp/u2024.txt", file_type="txt",
            file_size=1, status=STATUS_COMPLETED,
            effective_date=date(2024, 3, 1), version_tag="2024修订",
            created_at=datetime(2024, 3, 1),
        )
        old = Document(
            knowledge_base_id=kb.id, uploader_id=admin_id, filename="差旅办法-2023.txt",
            stored_name="u2023.txt", file_path="/tmp/u2023.txt", file_type="txt",
            file_size=1, status=STATUS_COMPLETED, created_at=datetime(2026, 9, 1),
        )
        db.add_all([current, old])
        db.flush()
        old.superseded_by_id = current.id

        db.add_all([
            DocumentChunk(document_id=current.id, chunk_index=0, page_number=None,
                          content="住宿标准 800 元/晚", char_count=12),
            DocumentChunk(document_id=old.id, chunk_index=0, page_number=None,
                          content="住宿标准 500 元/晚", char_count=12),
        ])
        db.commit()
        return {"kb_id": kb.id, "current_id": current.id, "old_id": old.id}


def _admin(session_factory, make_user):
    account = make_user("admin")
    with session_factory() as db:
        return db.get(User, account["id"]), account


# ==================== 取全文 ====================


def test_name_match_prefers_the_current_version(session_factory, make_user):
    """只说"差旅办法"时该拿到现行那份 —— 即使旧版是更晚上传的。"""
    user, account = _admin(session_factory, make_user)
    ids = _seed_two_versions(session_factory, account["id"])
    with session_factory() as db:
        out = tools.get_document(db, user, "差旅办法")
    got = out["results"][0]

    assert got["document_id"] == ids["current_id"], (
        '挑中了被取代的旧版 —— 排序里没有"现行优先"这一级'
    )
    assert got["is_current"] is True


def test_explicitly_named_old_version_is_returned_but_marked(session_factory, make_user):
    """点名要 2023 那份：给，但必须带上"已被谁取代"。"""
    user, account = _admin(session_factory, make_user)
    ids = _seed_two_versions(session_factory, account["id"])
    with session_factory() as db:
        out = tools.get_document(db, user, "差旅办法-2023")
    results = out["results"]

    assert len(results) == 1, "用户点名的事不该由系统替他拒绝"
    assert results[0]["document_id"] == ids["old_id"]
    assert results[0]["is_current"] is False
    assert results[0]["superseded_by_name"] == "差旅办法-2024.txt", (
        '只说"不是现行"没用来 —— 生成时要能告诉用户现行的是哪一份'
    )


def test_freshness_fields_present_on_current_hit(session_factory, make_user):
    """现行那份也要带凭证字段，否则答案写不出"依据哪一版"。"""
    user, account = _admin(session_factory, make_user)
    _seed_two_versions(session_factory, account["id"])
    with session_factory() as db:
        out = tools.get_document(db, user, "差旅办法-2024")
    got = out["results"][0]

    assert got["version_tag"] == "2024修订"
    assert got["effective_date"] == date(2024, 3, 1)


# ==================== 清单 ====================


def test_list_marks_non_current_and_counts_them(session_factory, make_user):
    """清单不许把失效文档混得跟现行一样 —— 但也不隐藏它（目录就该有目录的样子）。"""
    user, account = _admin(session_factory, make_user)
    ids = _seed_two_versions(session_factory, account["id"])
    with session_factory() as db:
        out = tools.list_documents(db, user)

    by_id = {i["document_id"]: i for i in out["items"]}
    assert by_id[ids["old_id"]]["is_current"] is False
    assert by_id[ids["current_id"]]["is_current"] is True
    assert out["non_current"] == 1, (
        "调用方要靠这个数在答案里说明「其中 1 份已失效」"
    )


# ==================== 标记必须真的进上下文 ====================


def test_context_header_labels_a_non_current_document():
    item = {
        "chunk_id": 1, "document_id": 2, "document_name": "差旅办法-2023.txt",
        "knowledge_base_id": 3, "page_number": None, "score": None,
        "content": "住宿标准 500 元/晚",
        "is_current": False, "superseded_by_name": "差旅办法-2024.txt",
        "version_tag": None, "effective_date": None,
    }
    text, adopted = prompt.build_context([item], max_chars=2000)

    assert len(adopted) == 1, "点名给的资料不该被 build_context 丢掉"
    assert "非现行" in text and "差旅办法-2024.txt" in text, (
        f"标记没渲染进上下文，模型看不到就等于没标：\n{text}"
    )


def test_context_header_carries_version_evidence():
    item = {
        "chunk_id": 1, "document_id": 2, "document_name": "差旅办法-2024.txt",
        "knowledge_base_id": 3, "page_number": 7, "score": 0.9,
        "content": "住宿标准 800 元/晚",
        "is_current": True, "superseded_by_name": None,
        "version_tag": "2024修订", "effective_date": date(2024, 3, 1),
    }
    text, _ = prompt.build_context([item], max_chars=2000)

    assert "2024修订" in text and "2024-03-01" in text
    assert "非现行" not in text, "现行文档不该被贴上失效标记"


def test_context_unchanged_for_results_without_freshness_fields():
    """没带时效字段的旧形状结果（例如别处构造的）必须照原样渲染，不能报错也不能多行。"""
    item = {
        "chunk_id": 1, "document_id": 2, "document_name": "手册.txt",
        "knowledge_base_id": 3, "page_number": 1, "score": 0.8, "content": "正文",
    }
    text, _ = prompt.build_context([item], max_chars=2000)

    assert "非现行" not in text and "版本" not in text
    assert "[1] 来源：手册.txt（第 1 页）" in text
