"""回放侧：未脱敏消息的 `meta.searched_kb_ids` 也要按当前权限收窄。

**为什么这条与本文件外的撤权测试不重复**：`test_history_revocation` 盯的是
"消息该不该整条隐藏 / 该不该进提示词"（判据 `_touched_revoked_kb`）——
普通 RAG 在 [X, Y] 里搜、只命中 Y 时，撤掉 X **不该**连坐这条消息。
正确；但消息活下来之后，`meta.searched_kb_ids` 仍原样回显 [X, Y]，
前端会显示「检索范围：X、Y」—— 把已无权访问的库 id 漏给用户。

所以要区分两件事，缺一不可：
  · **判据**（整条隐藏 / 进提示词）：只看真正引用的库（sources / catalog / faq），
    searched_kb_ids 只是范围，不能拿来连坐 —— 这条保持不变。
  · **回显**（meta.searched_kb_ids）：展示之前按当前可访问库**收窄**，
    撤掉的库不再出现在"检索范围"里。

口径：收回资料，不收回用户自己敲的字；且不改 ORM 对象（改了会被 flush 写回库）。
"""

from types import SimpleNamespace

from app.models import Conversation, Message
from app.services import conversation_service, knowledge_service

KB_X = 7        # 会被撤权
KB_Y = 8        # 全程有权


def _seed(session_factory, user_id: int, searched: list[int] | None) -> int:
    with session_factory() as db:
        conv = Conversation(user_id=user_id, title="年假能休几天")
        db.add(conv)
        db.flush()
        db.add(Message(conversation_id=conv.id, role="user", content="年假能休几天"))
        db.add(Message(
            conversation_id=conv.id,
            role="assistant",
            content="按现行制度是 5 天 [1]。",
            sources=[{
                "knowledge_base_id": KB_Y,   # 只引用了有权库 Y → 消息不该被隐藏
                "chunk_id": 1,
                "document_id": 1,
                "document_name": "考勤制度.md",
            }],
            meta={"answer_mode": "grounded", "hit": True, "searched_kb_ids": searched},
        ))
        db.commit()
        return conv.id


def _display(session_factory, user_id: int, conv_id: int, monkeypatch, allow):
    ids = list(allow) if allow is not None else None
    monkeypatch.setattr(
        knowledge_service, "get_accessible_kb_ids", lambda db, user: ids
    )
    with session_factory() as db:
        user = SimpleNamespace(id=user_id)
        conv = conversation_service.get_owned(db, user, conv_id)
        return conversation_service.load_messages_for_display(db, user, conv)[0]


def test_surviving_answer_scrubs_revoked_kb_from_displayed_scope(
    session_factory, make_user, monkeypatch
):
    """核心回归：消息因"只引用了 Y"而保留，但展示的检索范围不能再含已撤的 X。"""
    u = make_user()
    conv_id = _seed(session_factory, u["id"], searched=[KB_X, KB_Y])

    msgs = _display(session_factory, u["id"], conv_id, monkeypatch, allow=(KB_Y,))
    assistant = [m for m in msgs if m["role"] == "assistant"][0]
    # 消息本身没被隐藏（判据不变：范围不是引用）
    assert assistant["content"] == "按现行制度是 5 天 [1]。"
    # 但检索范围被收窄到当前有权库
    assert assistant["meta"]["searched_kb_ids"] == [KB_Y]
    # 其余 meta 原样保留
    assert assistant["meta"]["answer_mode"] == "grounded"
    assert assistant["meta"]["hit"] is True


def test_admin_keeps_full_scope(session_factory, make_user, monkeypatch):
    """管理员（allowed=None = 不受限）的检索范围一个都不能少。"""
    u = make_user()
    conv_id = _seed(session_factory, u["id"], searched=[KB_X, KB_Y])

    msgs = _display(session_factory, u["id"], conv_id, monkeypatch, allow=None)
    assistant = [m for m in msgs if m["role"] == "assistant"][0]
    assert assistant["meta"]["searched_kb_ids"] == [KB_X, KB_Y]


def test_null_scope_stays_null(session_factory, make_user, monkeypatch):
    """None = 当时的管理员"全部库"，不能被改写成 [] 看起来像"什么都没搜"。"""
    u = make_user()
    conv_id = _seed(session_factory, u["id"], searched=None)

    msgs = _display(session_factory, u["id"], conv_id, monkeypatch, allow=(KB_Y,))
    assistant = [m for m in msgs if m["role"] == "assistant"][0]
    assert assistant["meta"]["searched_kb_ids"] is None


def test_scrub_does_not_mutate_stored_message(session_factory, make_user, monkeypatch):
    """收窄只发生在这次返回的 dict 上，绝不写回数据库（否则原始证据被永久改写）。"""
    u = make_user()
    conv_id = _seed(session_factory, u["id"], searched=[KB_X, KB_Y])

    _display(session_factory, u["id"], conv_id, monkeypatch, allow=(KB_Y,))
    # 重新用不过滤的视角读一次库里的原值
    with session_factory() as db:
        row = db.query(Message).filter(
            Message.conversation_id == conv_id, Message.role == "assistant"
        ).one()
        assert row.meta["searched_kb_ids"] == [KB_X, KB_Y]
