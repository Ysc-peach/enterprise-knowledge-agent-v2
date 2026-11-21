"""撤权 × 历史回灌：被收回的库，不能借「接着上一句继续问」重新进入 Prompt。

**这个文件盯的是提示词，不是接口返回值。**

已有的防线是"回放脱敏"：撤掉某个库的授权后，历史里引用过它的答案在 UI 上变成
一句固定话术（`load_messages_for_display`）。但同一份历史还被 `load_history` 原样
拼进**下一轮的提示词** —— 于是留下一条 UI 上完全看不见的旁路：

    问 X（当时有权）→ 答案引用了 X 的原文 → 管理员撤销 X → UI 显示「内容已隐藏」
    → 用户在同一段会话里说「把刚才那段再列一遍」→ 原文进模型 → 原文再次被吐出来

而这一轮新答案的 `sources` 只含**本轮**检索到的资料，`_touched_revoked_kb` 抓不到它 ——
漏洞在响应体上是隐形的，只在提示词上现形。所以下面所有断言都落在
**真正交给模型的那段文本**上（`_prompt`）。

其余用例钉的是"别改坏旁边那几条"：
  · **整轮丢**（问答一对一起走），但别的轮次一个字都不能少 —— 用户自己的话不是被收回的资料；
  · 各种历史形状各自独立判定（新/旧 FAQ、新/旧清单、普通 RAG）—— 其中「只搜未中」那种
    **必须留下**：两个库里搜、只命中一个时，撤掉没命中的那个不该连坐；
  · 管理员（`allowed is None`）一条都不能少 —— 把 None 当空集合会抹光所有管理员的历史；
  · 两条路径对同一批消息**必须同判**（这才是「判据只写一份」能被守住的缘故）。

外部依赖全部替掉（检索 + LLM），一次真实 API 都不打。
"""

import logging
from types import SimpleNamespace

import pytest

from app.agent import graph as graph_mod
from app.config import settings
from app.db import session as db_session
from app.models import Conversation, Message
from app.rag import llm as llm_module
from app.services import conversation_service, knowledge_service, rag_service, vector_service

KB_X = 7            # 会被撤权的那个库
KB_Y = 8            # 全程有权的库
SECRET = "华南大区销售提成按回款净额的 8% 计提，2026 年起执行。"   # 只存在于 KB X
PUBLIC = "研发项目奖金按季度考核结果发放。"
KEPT = "研发项目奖金按季度考核结果发放，年底另发项目奖。"   # 有权那一轮的旧答案


def _hit(kb_id: int = KB_X, content: str = SECRET, chunk_id: int = 1) -> dict:
    return {
        "chunk_id": chunk_id,
        "document_id": chunk_id * 10,
        "document_name": "薪酬制度.txt",
        "knowledge_base_id": kb_id,
        "page_number": None,
        "score": 0.9,
        "content": content,
    }


def _source(kb_id: int = KB_X, index: int = 1) -> dict:
    """引用列表的一项 —— 判据读的就是这里的 `knowledge_base_id`。"""
    return {
        "index": index,
        "chunk_id": index,
        "document_id": index * 10,
        "document_name": "薪酬制度.txt",
        "knowledge_base_id": kb_id,
        "page_number": None,
        "score": 0.9,
        "retrieval_path": "vector",
        "snippet": SECRET[:40],
    }


@pytest.fixture
def chat_env(monkeypatch, session_factory):
    """替掉检索与生成（非流式 + 流式），「本轮命中哪个库」由用例自己拨。

    `answers` 按调用次序给答案。第一个答案会原样落进 `messages.content`，
    于是它成为**下一轮历史的原料** —— 那正是本文件要审的那条路。
    """
    monkeypatch.setattr(db_session, "new_session", session_factory)

    box: dict = {"results": [_hit()], "answers": [], "calls": []}

    def fake_search(db, user, query, kb_ids=None, top_k=5, rerank=False):
        return {
            "query": query, "top_k": top_k, "searched_kb_ids": [1],
            "results": box["results"], "reranked": False, "candidate_k": top_k,
        }

    def _answer(idx: int) -> str:
        return box["answers"][idx] if idx < len(box["answers"]) else "答 %d" % (idx + 1)

    def fake_chat(system, user_msg, history=None):
        box["calls"].append({"system": system, "user": user_msg, "history": history})
        return {
            "answer": _answer(len(box["calls"]) - 1),
            "usage": {"total_tokens": 10},
            "finish_reason": "stop",
        }

    def fake_stream(system, user, history=None, max_tokens=None, temperature=None):
        box["calls"].append({"system": system, "user": user, "history": history})
        yield {"type": "delta", "text": _answer(len(box["calls"]) - 1)}
        yield {"type": "end", "usage": {"total_tokens": 10}, "finish_reason": "stop"}

    monkeypatch.setattr(vector_service, "search", fake_search)
    monkeypatch.setattr(rag_service.llm, "chat", fake_chat)
    monkeypatch.setattr(llm_module, "stream_chat", fake_stream)
    return box


@pytest.fixture
def agent_env(monkeypatch, session_factory):
    """Agent 侧替身：判定节点固定「要查库 + 资料够了」，生成节点吐 `box["answer"]`。"""
    monkeypatch.setattr(db_session, "new_session", session_factory)

    box: dict = {"results": [_hit(KB_Y, PUBLIC, chunk_id=2)], "answer": "Agent 答", "calls": []}

    def fake_chat(system, user, max_tokens=None, temperature=None, history=None):
        box["calls"].append({"system": system, "user": user, "history": history})
        if system == graph_mod.ANALYZE_SYSTEM:
            return {"answer": "NEED", "usage": {}, "finish_reason": "stop"}
        if system == graph_mod.EVALUATE_SYSTEM:
            return {"answer": "SUFFICIENT", "usage": {}, "finish_reason": "stop"}
        return {"answer": box["answer"], "usage": {"total_tokens": 5}, "finish_reason": "stop"}

    def fake_search(db, user, query, kb_ids=None, top_k=None):
        return {
            "results": box["results"], "searched_kb_ids": kb_ids or [KB_Y],
            "reranked": False, "skipped_orphans": 0,
        }

    monkeypatch.setattr(graph_mod.llm, "chat", fake_chat)
    monkeypatch.setattr(graph_mod.tools, "search_knowledge", fake_search)
    return box


def _prompt(call: dict) -> str:
    """一次生成调用**真正交给模型的全部文本**：system + user + 历史逐条。"""
    parts = [call.get("system") or "", call.get("user") or ""]
    parts += [content for _role, content in (call.get("history") or [])]
    return "\n".join(parts)


def _ask(client, user, query: str, **extra) -> dict:
    return client.post(
        "/api/chat", json={"query": query, **extra}, headers=user["headers"]
    ).json()


def _last_prompt(box: dict) -> str:
    assert box["calls"], "这一轮压根没调模型，提示词断言落空"
    return _prompt(box["calls"][-1])


def _revoke(monkeypatch, *, allow=(KB_Y,)) -> None:
    """把「当前用户可访问的库」收拢到 `allow` —— 撤权就是从这一步发生的。"""
    ids = list(allow)
    monkeypatch.setattr(knowledge_service, "get_accessible_kb_ids", lambda db, user: ids)


def _seed(session_factory, user_id: int, turns: list[tuple]) -> int:
    """直接落库造会话，元素是 `(问题, 答案, sources, meta)`，时间正序。

    为什么绕开 API 手写行：旧形状（meta 里没有 `faq_kb_id` / `catalog_kb_ids`）
    是 2026-10-15 修复**之前**落的数据，现在的代码已经产不出来了。
    """
    with session_factory() as db:
        conv = Conversation(user_id=user_id, title=turns[0][0][:20])
        db.add(conv)
        db.flush()
        for question, answer, sources, meta in turns:
            db.add(Message(conversation_id=conv.id, role="user", content=question))
            db.add(Message(
                conversation_id=conv.id, role="assistant",
                content=answer, sources=sources, meta=meta,
            ))
        db.commit()
        return conv.id


def _revoked_and_follow_up(box, client, emp, session_factory, monkeypatch, turn):
    """「造一轮旧答案 → 撤掉它引用的库 → 在同一段会话里追问」，返回最后一轮的提示词。"""
    conv_id = _seed(session_factory, emp["id"], [turn])
    _revoke(monkeypatch)
    box["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]      # 本轮只碰有权的 Y
    body = _ask(client, emp, "把刚才那段再列一遍", conversation_id=conv_id)
    assert body["code"] == 0, body
    return _last_prompt(box), conv_id


# ==================== 主攻击路径：撤权后再追问 ====================


def test_revoked_turn_never_reenters_prompt(client, make_user, chat_env, monkeypatch):
    """撤权后继续追问：被收回的原文不许从历史里爬回提示词。

    顺带钉两件事：
      · 提示词里也不该出现脱敏占位句 —— 那句是 assistant 身份的文本，模型会把它当
        内容续写（「整轮丢弃」而不是「替换成占位句」的理由）；
      · 本轮自己检索到的、仍有权的资料照常进上下文（别把正常轮次一起打死）。
    """
    emp = make_user()

    # 第 1 轮：当时有权，答案原样引用了 KB X 的句子
    chat_env["results"] = [_hit(KB_X, SECRET)]
    chat_env["answers"] = ["关于提成：[1] " + SECRET]
    first = _ask(client, emp, "销售提成怎么算")["data"]

    # 撤销 X（只剩 Y）
    _revoke(monkeypatch)

    # 第 2 轮：本轮检索只碰 Y —— 提示词里若还有 SECRET，唯一来源就是历史
    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]
    chat_env["answers"] = ["本轮答复"]
    _ask(client, emp, "把刚才那段再列一遍", conversation_id=first["conversation_id"])

    prompt_text = _last_prompt(chat_env)
    assert SECRET not in prompt_text, (
        "已撤权的原文经历史回灌重新进入提示词 —— 回放脱敏被旁路"
    )
    assert conversation_service.REDACTED_ANSWER not in prompt_text, (
        "脱敏占位句被当成内容喂给模型：它会被续写，而不是被读成「这里没有内容」"
    )
    assert PUBLIC in prompt_text, "本轮有权检索到的资料被一起丢了"


def test_revoked_turn_drops_the_whole_pair_but_keeps_the_rest(
    client, make_user, chat_env, monkeypatch
):
    """丢的是**一整轮**：问题跟着答案一起走，但别的轮次一个字都不能少。

    只丢 assistant 会留下一条没有对应问题的孤立提问（对模型同样是噪声）；
    反过来把整段历史清空就是过度脱敏 —— 用户自己敲的字不是被收回的资料，
    那样撤过一次权，这段会话就再也问不动了。
    """
    emp = make_user()

    chat_env["results"] = [_hit(KB_X, SECRET)]
    chat_env["answers"] = ["提成政策：" + SECRET]
    first = _ask(client, emp, "第一问：提成")["data"]
    conv_id = first["conversation_id"]

    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]
    chat_env["answers"] = ["奖金按季度发"]
    second = _ask(client, emp, "第二问：奖金", conversation_id=conv_id)["data"]

    _revoke(monkeypatch)
    chat_env["answers"] = ["第三问答复"]
    assert _ask(client, emp, "第三问：再列一遍", conversation_id=conv_id)["code"] == 0, \
        "撤权之后这一段会话应当还能继续问，而不是整体失败"

    assert chat_env["calls"][-1]["history"] == [
        ("user", "第二问：奖金"),
        ("assistant", second["answer"]),
    ], "该丢的那一轮整轮消失、不该动的那一轮原样还在（含它自己的问题）"


# ==================== 历史形状：旧数据的回退读取 ====================


def test_legacy_faq_turn_never_reenters_prompt(
    client, make_user, chat_env, session_factory, monkeypatch
):
    """旧 FAQ 轮次（meta 里没有 faq_kb_id，只有 searched_kb_ids=[X]）同样不能回灌。

    FAQ 的 `searched_kb_ids` 恒为单元素 [faq.kb_id]（faq_service 一直这么写），
    在这批旧数据里它就是引用本身 —— 回放侧已据此脱敏，历史侧必须同判。
    """
    emp = make_user()
    prompt_text, _ = _revoked_and_follow_up(
        chat_env, client, emp, session_factory, monkeypatch,
        ("年假几天", "满一年 5 天，另可申请无薪假期。", [],
         {"answer_mode": "faq", "hit": True, "searched_kb_ids": [KB_X]}),
    )
    assert "满一年 5 天" not in prompt_text, "旧形状 FAQ 轮次绕过了历史侧的撤权判定"


def test_legacy_catalog_turn_never_reenters_prompt(
    client, make_user, chat_env, session_factory, monkeypatch
):
    """旧清单轮次（meta 里没有 catalog_kb_ids，searched_kb_ids=[X, Y]）不能回灌。

    清单正文列的就是检索范围内的全部文档 —— 对 catalog 而言**范围即引用**，
    所以 X 出现在 searched_kb_ids 里就足以判定「这轮触碰了 X」。
    """
    emp = make_user()
    listed = "【薪酬库】《销售提成制度.md》已完成；【研发库】《项目奖金办法.md》已完成。"
    prompt_text, _ = _revoked_and_follow_up(
        chat_env, client, emp, session_factory, monkeypatch,
        ("有哪些文档", listed, [],
         {"answer_mode": "catalog", "hit": True, "searched_kb_ids": [KB_X, KB_Y]}),
    )
    assert "销售提成制度.md" not in prompt_text, "旧形状清单轮次绕过了历史侧的撤权判定"
    assert listed not in prompt_text


def test_plain_rag_turn_survives_when_only_the_unhit_kb_was_revoked(
    client, make_user, chat_env, session_factory, monkeypatch
):
    """🔴 普通 RAG 轮次**不该**被丢：搜过 X 和 Y，但只命中 Y —— 撤掉 X 与本条无关。

    这条是整个文件里最容易被"顺手把 searched_kb_ids 也拿来判"写坏的：
    对普通 RAG 而言 searched_kb_ids 是纯**检索范围**，范围不等于引用。
    拿它判会把"三库搜一中一、另两个后来撤权"的答案误连坐 —— 回放侧早就定了这条口径，
    历史侧一旦不一致，用户看到的就是"UI 里还在、模型却说没听过"。
    """
    emp = make_user()
    prompt_text, _ = _revoked_and_follow_up(
        chat_env, client, emp, session_factory, monkeypatch,
        ("奖金怎么发", KEPT, [_source(KB_Y)],
         {"answer_mode": "grounded", "hit": True, "searched_kb_ids": [KB_X, KB_Y]}),
    )
    assert KEPT in prompt_text, "只命中 Y 的普通 RAG 轮次因为「搜过 X」被连坐丢掉"
    assert ("user", "奖金怎么发") in chat_env["calls"][-1]["history"], \
        "答案留下了、问题却没了 —— 配对纪律被破"


# ==================== 管理员：allowed is None ≠ 没有任何库 ====================


def test_admin_history_is_never_dropped(client, make_user, chat_env, session_factory):
    """管理员可访问一切（`get_accessible_kb_ids` 返回 None），历史一条都不该少。

    把 None 当空集合的话，「任何 kb_id 都不在 allowed 里」会恒成立 →
    **所有**管理员会话的每一轮都被丢弃：整条防线一开就废掉一整类用户。
    这里不 patch 那个函数，让它按真实语义对管理员返回 None。
    """
    admin = make_user("admin")
    conv_id = _seed(session_factory, admin["id"], [(
        "销售提成怎么算", "提成政策：" + SECRET, [_source(KB_X)],
        {"answer_mode": "grounded", "hit": True, "searched_kb_ids": [KB_X]},
    )])

    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]
    chat_env["answers"] = ["答复"]
    assert _ask(client, admin, "再列一遍", conversation_id=conv_id)["code"] == 0

    assert chat_env["calls"][-1]["history"] == [
        ("user", "销售提成怎么算"),
        ("assistant", "提成政策：" + SECRET),
    ], "管理员的历史被当成「引用了无权库」整段丢光"


# ==================== 三条问答路径同判 ====================


def _gen_calls(box: dict) -> list[dict]:
    """生成节点的调用（判定节点的 system 一眼可辨，历史本来就不发给它们）。"""
    judges = (graph_mod.ANALYZE_SYSTEM, graph_mod.EVALUATE_SYSTEM, graph_mod.DIRECT_SYSTEM)
    return [c for c in box["calls"] if c["system"] not in judges]


def test_stream_paths_apply_the_same_ruling(
    client, make_user, chat_env, agent_env, session_factory, monkeypatch
):
    """RAG 流式、Agent 非流式、Agent 流式都不能留这条旁路。

    `load_history` 有三个调用点（rag_service._prepare、agent_service.answer、
    agent_service 的流式生成器）：只修其中一个，另外两个仍是后门 ——
    而流式那条还是"响应头已发出、连错误都改不了状态码"的路径，最容易漏。

    每段都种**两轮**（被撤的一轮 + 仍有权的一轮）：只种被撤那一轮的话，修好之后
    历史直接空掉，"确实没泄漏"和"根本没送历史"就分不开，断言成了空转。
    有权那一轮必须在提示词里、被撤那一轮必须不在 —— 两头都验，判据才算真的生效。
    """
    emp = make_user()
    revoked_turn = ("销售提成怎么算", "提成：" + SECRET, [_source(KB_X)],
                    {"answer_mode": "grounded", "hit": True, "searched_kb_ids": [KB_X]})
    allowed_turn = ("奖金怎么发", KEPT, [_source(KB_Y)],
                    {"answer_mode": "grounded", "hit": True, "searched_kb_ids": [KB_Y]})

    def seeded() -> int:
        return _seed(session_factory, emp["id"], [revoked_turn, allowed_turn])

    def judge(calls: list[dict], where: str) -> None:
        assert calls, "%s：生成节点压根没被调用，这条用例落空了" % where
        for call in calls:
            prompt_text = _prompt(call)
            assert SECRET not in prompt_text, "%s：仍在回灌已撤权的原文" % where
            assert KEPT in prompt_text, "%s：仍有权的那一轮也没进提示词" % where

    _revoke(monkeypatch)

    # —— RAG 流式 ——
    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]
    chat_env["answers"] = ["流式答复"]
    with client.stream(
        "POST", "/api/chat/stream",
        json={"query": "再列一遍", "conversation_id": seeded()}, headers=emp["headers"],
    ) as resp:
        assert resp.status_code == 200
    judge(chat_env["calls"], "RAG 流式")

    # —— Agent 非流式 ——
    agent_env["answer"] = "Agent 答复"
    body = client.post(
        "/api/agent/chat",
        json={"query": "再列一遍", "conversation_id": seeded()},
        headers=emp["headers"],
    ).json()
    assert body["code"] == 0, body
    judge(_gen_calls(agent_env), "Agent 非流式")

    # —— Agent 流式（历史在生成器里用**新 session** 取，是第三个调用点）——
    agent_env["calls"].clear()
    with client.stream(
        "POST", "/api/agent/chat/stream",
        json={"query": "再列一遍", "conversation_id": seeded()}, headers=emp["headers"],
    ) as resp:
        assert resp.status_code == 200
    judge(_gen_calls(agent_env), "Agent 流式")


# ==================== 判据只有一份，所以两条路径不可能打架 ====================

# 每个形状 `(问题, 答案, sources, meta, 该不该放行)`。
# 放行 = 既能在回放里看到原文，也该被拼进下一轮的提示词；两条路径必须给同一个答案。
_SHAPES: dict[str, tuple] = {
    "faq_new": ("faq 新", "FAQ 新答案",
                [], {"answer_mode": "faq", "hit": True,
                     "faq_kb_id": KB_X, "searched_kb_ids": [KB_X]}, False),
    "faq_legacy": ("faq 旧", "FAQ 旧答案",
                   [], {"answer_mode": "faq", "hit": True,
                        "searched_kb_ids": [KB_X]}, False),
    "catalog_new": ("清单新", "清单 新正文",
                    [], {"answer_mode": "catalog", "hit": True,
                         "catalog_kb_ids": [KB_X]}, False),
    "catalog_legacy": ("清单旧", "清单 旧正文",
                       [], {"answer_mode": "catalog", "hit": True,
                            "searched_kb_ids": [KB_X, KB_Y]}, False),
    # 普通 RAG：命中有权的 Y，只是"也搜过"被撤的 X —— 范围不是引用，不该连坐
    "rag_scope_only": ("只搜未中", "RAG 范围未命中答案",
                       [_source(KB_Y)], {"answer_mode": "grounded", "hit": True,
                                         "searched_kb_ids": [KB_X, KB_Y]}, True),
    # 普通 RAG：命中的正是被撤的 X —— 该判
    "rag_cites_x": ("引用撤库", "RAG 引用已撤答案",
                   [_source(KB_X)], {"answer_mode": "grounded", "hit": True,
                                     "searched_kb_ids": [KB_X, KB_Y]}, False),
}


def test_display_and_history_never_disagree(
    client, make_user, chat_env, session_factory, monkeypatch
):
    """同一批消息：「回放要不要藏起来」与「历史能不能进 Prompt」必须逐条同判。

    这条是防漂移的根。判据里那几条条件规则（FAQ 的单元素 searched_kb_ids、清单的
    「范围即引用」、普通 RAG 不许按范围连坐）一旦在两处各写一遍，迟早一边改一边不改
    —— 而症状正是"UI 已脱敏、模型还在念"，也就是本次修的漏洞本身。
    """
    emp = make_user()
    # 窗口开到能装下全部形状：否则最旧那一轮是被**轮数上限**挡掉的，
    # 判据的结论就没人验了（"两种不同的原因给出同一个绿"正是这里最怕的）。
    monkeypatch.setattr(settings, "CONVERSATION_MAX_HISTORY_TURNS", len(_SHAPES) + 2)
    conv_id = _seed(session_factory, emp["id"],
                    [(q, a, s, m) for q, a, s, m, _ok in _SHAPES.values()])
    _revoke(monkeypatch)

    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]
    chat_env["answers"] = ["本轮答复"]
    assert _ask(client, emp, "再列一遍", conversation_id=conv_id)["code"] == 0
    history_texts = {content for _role, content in chat_env["calls"][-1]["history"]}

    with session_factory() as db:
        user = SimpleNamespace(id=emp["id"])   # 权限函数已被替身接管，不需要真 role
        conv = conversation_service.get_owned(db, user, conv_id)
        msgs, _more = conversation_service.load_messages_for_display(db, user, conv)

    redacted = [m for m in msgs if m["role"] == "assistant"
                and m["content"] == conversation_service.REDACTED_ANSWER]
    assert len(redacted) == 5, "回放侧的隐藏条数变了（应为 5），本条用例的前提没了"

    for name, (_question, answer, _s, _m, keep) in _SHAPES.items():
        in_display = answer in {m["content"] for m in msgs}
        in_history = answer in history_texts
        assert in_display is keep, "%s：回放侧的既有判定变了（应为 %s）" % (name, keep)
        assert in_history is keep, (
            "%s：历史侧判成 %s、回放侧判成 %s —— 两条路径的判据已经分叉"
            % (name, in_history, in_display)
        )


def test_dropped_turn_takes_its_question_with_it(
    client, make_user, chat_env, session_factory, monkeypatch
):
    """被挡下的那一轮，它的问题也不该单独留在提示词里（配对纪律）。

    这条与 `test_display_and_history_never_disagree` 分工不同：那条管"判得一致"，
    这条管"丢得干净" —— 只丢答案会留下一条没有答案的孤立提问，模型会把它当成
    "刚才问过但没答上"的新话题重新检索一遍。
    """
    emp = make_user()
    conv_id = _seed(session_factory, emp["id"], [(
        "提成到底几个点", "提成：" + SECRET, [_source(KB_X)],
        {"answer_mode": "grounded", "hit": True, "searched_kb_ids": [KB_X]},
    )])
    _revoke(monkeypatch)

    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]
    chat_env["answers"] = ["本轮答复"]
    assert _ask(client, emp, "再列一遍", conversation_id=conv_id)["code"] == 0

    assert chat_env["calls"][-1]["history"] == [], \
        "答案丢了、问题还留着 —— 留下一条没有对应答案的孤立提问"


# ==================== 丢弃要可归因，但痕迹里不能有正文 ====================


def test_revoked_history_drop_is_logged_without_content(
    client, make_user, chat_env, session_factory, monkeypatch, caplog
):
    """撤权导致的整轮丢弃**必须有日志**，而日志里**不能有内容**。

    没有痕迹的话，"这段会话怎么越问越短"完全无从归因（它不是报错，用户看不到任何异常）；
    把正文打进日志，等于同一段文字换个出口再泄漏一次。
    """
    emp = make_user()
    conv_id = _seed(session_factory, emp["id"], [(
        "提成到底几个点", "提成：" + SECRET, [_source(KB_X)],
        {"answer_mode": "grounded", "hit": True, "searched_kb_ids": [KB_X]},
    )])
    _revoke(monkeypatch)

    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]
    chat_env["answers"] = ["本轮答复"]
    with caplog.at_level(logging.WARNING, logger="app.services.conversation_service"):
        assert _ask(client, emp, "再列一遍", conversation_id=conv_id)["code"] == 0

    lines = [r.getMessage() for r in caplog.records
             if "conv=%s" % conv_id in r.getMessage()]
    assert lines, "撤权造成的丢弃没有任何日志，事后无从归因"
    assert any("丢弃 1 轮" in ln for ln in lines), \
        "日志没写丢了几轮：%s" % lines
    for r in caplog.records:
        assert SECRET not in r.getMessage(), "被撤权的原文进了日志 —— 换个出口继续泄漏"
