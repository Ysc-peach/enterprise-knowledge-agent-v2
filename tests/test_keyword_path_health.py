"""关键词路（MySQL FULLTEXT）可用性自检的守卫测试。

为什么要有这一组：
2026-10-27 实测——MySQL 服务停启之后 `document_chunks` 的 FULLTEXT 辅助索引与基表
失配，`MATCH ... AGAINST` 对**任何**中文词都返回 0 行（natural / boolean 两种模式
都是），而 `SELECT 1` 照样通、向量路照样出结果、RRF 照样融合、接口 200。
于是「混合检索」静默退化成「向量单路」，界面上没有任何地方说这件事。
`OPTIMIZE TABLE document_chunks` 之后立刻恢复。

这条链路 `/health` 抓不到（它只证明连得上），评测也抓不到（退化后仍有召回），
所以把它做成自检里的一项，判据用两条召回路的**分歧**而不是 MATCH 的绝对条数。
"""

from app.models.document import STATUS_COMPLETED, Document
from app.models.document_chunk import DocumentChunk
from app.services import vector_service


# ==================== 判据本身（纯函数，不碰数据库）====================


def test_verdict_ok_when_both_paths_recall():
    """字面路与 FULLTEXT 路都有召回 → 索引可用。"""
    verdict, hint = vector_service._keyword_verdict(3, 5, 5)
    assert verdict == "ok", (verdict, hint)


def test_verdict_flags_fulltext_index_out_of_sync():
    """🔴 这条就是 2026-10-27 事故的形状：字面路找得到、FULLTEXT 路一条都不回。

    断言里带上「怎么办」：这一项的价值在于把人引向 rebuild，而不是引向重灌数据
    （重灌向量对这条故障毫无关系）。
    """
    verdict, hint = vector_service._keyword_verdict(3, 5, 0)
    assert verdict == "not_usable", (verdict, hint)
    assert "OPTIMIZE TABLE document_chunks" in hint, hint


def test_verdict_empty_when_nothing_to_probe():
    """字面路本来就是 0（库里没有已处理文档 / 没选出可用探针词）→ 报 empty。

    ⚠️ 不许报 ok：没有证据时说「健康」，和 2026-10-14 那次「把读不到报成 0 条向量」
    是同一类谎 —— 管理员会据此认为关键词路没问题。
    """
    verdict, hint = vector_service._keyword_verdict(3, 0, 0)
    assert verdict == "empty", (verdict, hint)
    assert "不能证明" in hint, hint


def test_verdict_unknown_when_store_has_no_fulltext_path():
    """非 MySQL 方言没有第二条召回路 → 无从比较，报 unknown（不许默认 ok）。"""
    verdict, hint = vector_service._keyword_verdict(None, 3, 0)
    assert verdict == "unknown", (verdict, hint)
    assert "FULLTEXT" in hint, hint


# ==================== 探针词选择（真库行为，SQLite 上跑字面路）====================


def _seed_chunk(db, content, status=STATUS_COMPLETED, doc_id=1, index=0):
    db.add(
        Document(
            id=doc_id,
            knowledge_base_id=1,
            uploader_id=1,
            filename="d.md",
            stored_name="d.md",
            file_path="/d.md",
            file_type="md",
            file_size=len(content),
            status=status,
            chunk_count=1,
            char_count=len(content),
        )
    )
    db.add(
        DocumentChunk(
            document_id=doc_id, chunk_index=index, page_number=None,
            char_count=len(content), content=content,
        )
    )
    db.commit()


def test_probe_terms_come_from_indexed_content(session_factory):
    """探针词必须取自库里真实存在的正文，而且是提词器认的词（≥2 字、非停用词）。

    写死一个词不行：那个词可能根本不在客户的库里，自检就会永远报 empty。
    """
    db = session_factory()
    _seed_chunk(db, "员工入职满一年后可享受带薪年假五天，加班需提前申请调休。")

    terms = vector_service._probe_keyword_terms(db)
    assert terms, terms
    for t in terms:
        assert len(t) >= 2, t
        # 探针词一定能在正文里字面找到，否则「字面路应有召回」这个前提不成立
        assert t in "员工入职满一年后可享受带薪年假五天，加班需提前申请调休。", t
    db.close()


def test_probe_terms_skip_documents_that_are_not_completed(session_factory):
    """⚠️ 探针不许用处理中/失败文档的块。

    检索路只认 completed（口径在 search_by_keywords 里），拿没处理完的正文去探测
    会得到「字面路也召回 0」，于是索引坏没坏都报成 empty —— 自检就瞎了。
    """
    db = session_factory()
    _seed_chunk(db, "正在处理中的制度正文内容若干字", status="processing", doc_id=7, index=0)

    assert vector_service._probe_keyword_terms(db) == []
    db.close()


def test_probe_terms_empty_when_no_documents(session_factory):
    db = session_factory()
    assert vector_service._probe_keyword_terms(db) == []


# ==================== 接线：判据要真的出现在自检出口上 ====================


def test_compare_keyword_paths_returns_none_off_mysql(session_factory):
    """SQLite 上「比较两条路」这个动作本身不成立，必须返回 None 而不是 (0, 0)。

    返回 (0, 0) 会被判成 empty，而 SQLite 环境里明明有数据 —— 那是把「不适用」
    说成「没有数据」，同样是假数据。
    """
    db = session_factory()
    _seed_chunk(db, "员工入职满一年后可享受带薪年假五天。")
    assert vector_service._compare_keyword_paths(db, ["年假"]) is None
    db.close()


def test_self_check_reports_keyword_path(client, make_user, session_factory, monkeypatch):
    """自检出口必须带着这一项，且 SQLite（没有第二条召回路）诚实报 unknown。

    ⚠️ 必须先造出**有正文**的已完成文档：没有可比对的正文时报 empty 才是对的
    （"库里没数据"与"这个方言没法测"是两件事，混成一个值管理员就分不出来）。
    """
    admin = make_user("admin")
    db = session_factory()
    _seed_chunk(db, "员工入职满一年后可享受带薪年假五天，加班需提前申请调休。")
    db.close()
    monkeypatch.setattr(vector_service.vector_store, "health", lambda: {
        "server_version": "2.6.15", "collection": "document_chunks",
        "collection_exists": True, "collections": ["document_chunks"],
    })

    data = client.get("/api/vector/health", headers=admin["headers"]).json()["data"]
    assert data["keyword_path"] == "unknown", data
    # 探过的词也要带出来：管理员要能复核「它到底拿什么词测的」
    assert data["keyword_path_probe_terms"], data


def test_self_check_surfaces_not_usable_from_probe(client, make_user, monkeypatch):
    """🔴 变异守卫：把「判据算出来了但没塞进出口」这一类接线断掉必须变红。

    只钉纯函数是不够的 —— 纯函数测的是「会不会判断」，这条测的是「判断结果有没有
    真的走到管理员眼前」。两者缺一个，事故照样静默。
    """
    admin = make_user("admin")
    monkeypatch.setattr(vector_service.vector_store, "health", lambda: {
        "server_version": "2.6.15", "collection": "document_chunks",
        "collection_exists": True, "collections": ["document_chunks"],
    })
    monkeypatch.setattr(vector_service, "_probe_keyword_terms", lambda db: ["年假", "带薪"])
    # (字面路召回行数, FULLTEXT 路召回行数) —— 事故当天的读数：字面有、FULLTEXT 全空
    monkeypatch.setattr(vector_service, "_compare_keyword_paths", lambda db, terms: (4, 0))

    data = client.get("/api/vector/health", headers=admin["headers"]).json()["data"]
    assert data["keyword_path"] == "not_usable", data
    assert "OPTIMIZE TABLE document_chunks" in data["keyword_path_hint"], data


def test_compare_keyword_paths_reports_probe_failed_when_the_query_errors(
    client, make_user, monkeypatch
):
    """FULLTEXT 索引**不存在**时 MySQL 直接报错（1191），而不是返回空。

    这时不许猜一个处置（OPTIMIZE 修不了「索引压根没建」，要补迁移），也不许让整张
    自检卡跟着一起挂 —— 管理员还要靠它看向量路。

    两个判据分开写：
      · 结论必须是 `probe_failed`，**不能和「本方言没有第二条召回路」共用 unknown**。
        2026-10-27 在演示栈上真删了一次索引才看出来：混成一个值时界面上写的是
        「本环境没有第二条召回路」，那会让人以为是自己的环境不支持，
        而不是线上关键词路已经挂了。
      · hint 要带上原始报错（那句话本身就是真正的原因），但只到错误摘要为止 ——
        SQL 原文与堆栈指引不该出现在接口响应里。
    """
    admin = make_user("admin")
    monkeypatch.setattr(vector_service.vector_store, "health", lambda: {
        "server_version": "2.6.15", "collection": "document_chunks",
        "collection_exists": True, "collections": ["document_chunks"],
    })
    monkeypatch.setattr(vector_service, "_probe_keyword_terms", lambda db: ["年假"])

    def _boom(db, terms):
        raise RuntimeError(
            '(pymysql.err.OperationalError) (1191, "Can\'t find FULLTEXT index matching '
            'the column list") [SQL: SELECT document_chunks.id FROM document_chunks]\n'
            "(Background on this error at: https://sqlalche.me/e/20/f405)"
        )

    monkeypatch.setattr(vector_service, "_compare_keyword_paths", _boom)

    body = client.get("/api/vector/health", headers=admin["headers"]).json()
    assert body["code"] == 0, body
    data = body["data"]
    assert data["keyword_path"] == "probe_failed", data
    hint = data["keyword_path_hint"]
    assert "1191" in hint, hint
    assert "[SQL:" not in hint, hint
    assert "sqlalche.me" not in hint, hint

