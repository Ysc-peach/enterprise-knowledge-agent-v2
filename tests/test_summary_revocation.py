"""撤权 × 会话摘要：`a257403` 关掉的是**历史**那条旁路，**摘要**这条还开着。

**这个文件盯的是提示词里的摘要段，不是接口返回值。**

上一轮修完之后，同一段会话里还剩一条平行路径：摘要正文是撤权**之前**由那些轮次压出来的
一段话，它既不带 kb id、也不随权限变化重算，却被 `summary_section(conv)` 无条件拼进
**system**（`rag_service._prepare` / `agent_service.answer` / `agent_service` 的流式生成器）。
于是：

    问 X（当时有权）→ 轮次被压进摘要 → 管理员撤销 X → 历史侧整轮丢弃 ✔
    → 但摘要仍然带着 X 的内容，在后面**每一轮**的 system 里照常供着

"撤权后历史回放再校验"这句话因此仍然是假的，只是从历史那一层挪到了摘要这一层。
处置方式与历史侧同型但更轻：**读侧整段不拼**（不是改写 `conv.summary` —— 那是把
安全 fix 做成不可逆数据删除，见 `conversation_service` 里回放侧同一段理由）。

其余用例钉的是"别把摘要本身做坏"：
  · **有权时必须照常拼**（每条负向断言都要有正向搭档，否则"摘要永远不拼"也能全绿）；
  · 管理员（`allowed is None`）不受限；
  · **没有摘要 ⇒ 零额外查询**（这条判定每个请求都跑，扫全表就是披着安全皮的绩效 bug）；
  · **库里存的摘要一个字都不许动**；
  · 普通 RAG「搜过 X 但只命中 Y」那种轮次**不该**连坐 —— 判据仍然只有 `_touched_revoked_kb`；
  · 写侧：撤权之后的摘要刷新不许把被撤的那一轮重新折进摘要（否则读侧修好也会 decay）。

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
from app.rag import prompt
from app.services import conversation_service, knowledge_service, rag_service, vector_service

KB_X = 7            # 会被撤权的那个库
KB_Y = 8            # 全程有权的库
SECRET = "华南大区销售提成按回款净额的 8% 计提，2026 年起执行。"   # 只存在于 KB X
PUBLIC = "研发项目奖金按季度考核结果发放。"
KEPT = "研发项目奖金按季度考核结果发放，年底另发项目奖。"
# 摘要正文：撤权发生**之前**由那些轮次压出来的一句话，仍然带着 X 的原句。
# 它就是这条旁路的载体 —— 断言只认它，不认历史（历史那条路归 test_history_revocation.py）。
SUMMARY = "此前聊过销售提成：" + SECRET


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
    """替掉检索与生成（非流式 + 流式），并把**摘要调用单独记一路**。

    摘要那次调用走的也是 `llm.chat`（system 是 `SUMMARY_SYSTEM`）。不分开记的话，
    一次刷新会把 `calls` 撑长一条，`calls[-1]["system"]` 就不是本轮的提示词了 ——
    断言会落在摘要模型的系统提示词上，绿得毫无意义。分路是
    `tests/test_conversation_summary.py` 已有的做法，这里照搬。
    """
    monkeypatch.setattr(db_session, "new_session", session_factory)

    box: dict = {"results": [_hit()], "answers": [], "calls": [], "summaries": []}

    def fake_search(db, user, query, kb_ids=None, top_k=5, rerank=False):
        return {
            "query": query, "top_k": top_k, "searched_kb_ids": [1],
            "results": box["results"], "reranked": False, "candidate_k": top_k,
        }

    def _answer(idx: int) -> str:
        return box["answers"][idx] if idx < len(box["answers"]) else "答 %d" % (idx + 1)

    def fake_chat(system, user_msg, history=None, max_tokens=None, temperature=None):
        if system == prompt.SUMMARY_SYSTEM:
            box["summaries"].append(user_msg)
            return {"answer": "摘要 v%d" % len(box["summaries"]),
                    "usage": {"total_tokens": 1}, "finish_reason": "stop"}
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

    box: dict = {"results": [_hit(KB_Y, PUBLIC, chunk_id=2)], "answer": "Agent 答",
                 "calls": [], "summaries": []}

    def fake_chat(system, user, max_tokens=None, temperature=None, history=None):
        if system == prompt.SUMMARY_SYSTEM:
            box["summaries"].append(user)
            return {"answer": "摘要 v%d" % len(box["summaries"]),
                    "usage": {"total_tokens": 1}, "finish_reason": "stop"}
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


def _revoke(monkeypatch, *, allow=(KB_Y,)) -> None:
    """把「当前用户可访问的库」收拢到 `allow` —— 撤权就是从这一步发生的。"""
    ids = list(allow)
    monkeypatch.setattr(knowledge_service, "get_accessible_kb_ids", lambda db, user: ids)


def _summary_on(monkeypatch, *, window: int = 5, trigger: int = 10) -> None:
    """打开摘要开关（默认关，且 `CONVERSATION_SUMMARY_ENABLED=False` 时判定根本不会跑到）。"""
    monkeypatch.setattr(settings, "CONVERSATION_SUMMARY_ENABLED", True)
    monkeypatch.setattr(settings, "CONVERSATION_MAX_HISTORY_TURNS", window)
    monkeypatch.setattr(settings, "CONVERSATION_SUMMARY_TRIGGER_TURNS", trigger)


def _ask(client, user, query: str, **extra) -> dict:
    body = client.post("/api/chat", json={"query": query, **extra}, headers=user["headers"]).json()
    assert body["code"] == 0, body
    return body["data"]


def _last_system(box: dict) -> str:
    """最后一次**本轮生成**收到的 system —— 摘要段只可能出现在这里。"""
    assert box["calls"], "这一轮压根没调模型，提示词断言落空"
    return box["calls"][-1]["system"]


def _seed(session_factory, user_id: int, turns: list[tuple], *, summary: str | None = SUMMARY) -> int:
    """落一批消息，并把「撤权之前生成好的摘要」写进会话。

    `summary_upto_id` 取最后一条 assistant 的 id —— 即**全部**这些轮次都已折进摘要，
    这正是出事的那个状态：摘要覆盖了引用 X 的轮次，而摘要正文里没有 kb id 可判。

    为什么绕开真实的摘要生成流程：本文件要审的是"摘要已经存在、权限已经变了"这一刻，
    靠聊够轮数把它压出来会让每条用例都依赖窗口/触发阈值，红了说不清是判据坏了还是
    时机没到（写侧那两条用例例外 —— 它们审的就是时机，走的是真流程）。
    """
    with session_factory() as db:
        conv = Conversation(user_id=user_id, title=turns[0][0][:20])
        db.add(conv)
        db.flush()
        last_assistant = None
        for question, answer, sources, meta in turns:
            db.add(Message(conversation_id=conv.id, role="user", content=question))
            last_assistant = Message(
                conversation_id=conv.id, role="assistant",
                content=answer, sources=sources, meta=meta,
            )
            db.add(last_assistant)
        db.flush()
        conv.summary = summary
        # 没有摘要时也不该留覆盖位置：那种状态读侧要按"判不了来源"处理
        conv.summary_upto_id = last_assistant.id if summary else None
        db.commit()
        return conv.id


def _x_turn() -> tuple:
    """引用了 KB X 的一轮（撤权后它就是摘要的来源污染）。"""
    return ("销售提成怎么算", "提成：" + SECRET, [_source(KB_X)],
            {"answer_mode": "grounded", "hit": True, "searched_kb_ids": [KB_X]})


def _y_turn() -> tuple:
    return ("奖金怎么发", KEPT, [_source(KB_Y)],
            {"answer_mode": "grounded", "hit": True, "searched_kb_ids": [KB_Y]})


def _stream(client, emp, conv_id) -> None:
    with client.stream(
        "POST", "/api/chat/stream",
        json={"query": "再问一句", "conversation_id": conv_id}, headers=emp["headers"],
    ) as resp:
        assert resp.status_code == 200


# ==================== 读侧：撤权后摘要不许再拼进 system ====================


def test_revoked_summary_is_not_spliced_into_system_prompt(
    client, make_user, chat_env, session_factory, monkeypatch
):
    """撤掉 X 之后，由 X 的轮次压出来的摘要必须整段不进 system。

    本轮检索只碰有权的 Y（`PUBLIC` 进的是 user 消息，不是 system），
    所以 system 里若还出现 SECRET，唯一来源就是摘要段。
    """
    emp = make_user()
    _summary_on(monkeypatch)
    conv_id = _seed(session_factory, emp["id"], [_x_turn()])
    _revoke(monkeypatch)

    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]
    _ask(client, emp, "再问一句", conversation_id=conv_id)

    system = _last_system(chat_env)
    assert SECRET not in system, "已撤权的内容经摘要段重新进入 system"
    assert SUMMARY not in system
    assert system.startswith(prompt.SYSTEM_PROMPT), "摘要段之外的规则文本被改动"


def test_summary_still_injected_while_access_is_intact(
    client, make_user, chat_env, session_factory, monkeypatch
):
    """🔴 正向搭档：权限没变时，同一段会话的摘要必须照常拼进 system。

    没有这条，`test_revoked_summary_is_not_spliced_into_system_prompt` 会因为
    "摘要段根本没接进提示词"而恒绿 —— 那正是这类安全用例最容易成的假绿形状。
    """
    emp = make_user()
    _summary_on(monkeypatch)
    conv_id = _seed(session_factory, emp["id"], [_x_turn()])
    _revoke(monkeypatch, allow=(KB_X, KB_Y))     # X 没被撤

    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]
    _ask(client, emp, "再问一句", conversation_id=conv_id)

    system = _last_system(chat_env)
    assert SUMMARY in system, "有权时摘要也不拼了：读侧被做成了「摘要永久失效」"
    assert prompt.SUMMARY_HEADER in system


def test_admin_keeps_the_summary_section(client, make_user, chat_env, session_factory, monkeypatch):
    """管理员：`get_accessible_kb_ids` 返回 None（不受限），摘要照拼。

    把 None 当空集合的话，`kb_id not in allowed` 恒真 → 所有管理员会话的摘要永久失效。
    这里不 patch 那个函数，让它按真实语义对管理员返回 None。
    """
    admin = make_user("admin")
    _summary_on(monkeypatch)
    conv_id = _seed(session_factory, admin["id"], [_x_turn()])

    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]
    _ask(client, admin, "再问一句", conversation_id=conv_id)

    assert SUMMARY in _last_system(chat_env), "管理员的摘要被当成「覆盖了无权库」整段丢掉"


def test_summary_covering_legacy_faq_turn_is_suppressed(
    client, make_user, chat_env, session_factory, monkeypatch
):
    """旧 FAQ 轮次（meta 里没有 faq_kb_id，只有 searched_kb_ids=[X]）同样能判住摘要。

    摘要侧不许自己发明判据：它扫的是覆盖范围内的消息，判定必须走 `_touched_revoked_kb`
    —— 那三条条件规则（旧 FAQ 的单元素 searched_kb_ids、旧清单的范围即引用）
    在回放/历史两侧都已经生效，摘要侧漏一条就是"两处判反"。
    """
    emp = make_user()
    _summary_on(monkeypatch)
    conv_id = _seed(session_factory, emp["id"], [(
        "年假几天", "满一年 5 天，另可申请无薪假期。", [],
        {"answer_mode": "faq", "hit": True, "searched_kb_ids": [KB_X]},
    )])
    _revoke(monkeypatch)

    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]
    _ask(client, emp, "再问一句", conversation_id=conv_id)

    assert SUMMARY not in _last_system(chat_env), "旧形状 FAQ 轮次没被摘要侧判住"


def test_summary_covering_scope_only_rag_turn_is_still_injected(
    client, make_user, chat_env, session_factory, monkeypatch
):
    """🔴 「搜过 X、只命中 Y」的普通 RAG 轮次**不该**连坐 —— 摘要侧同判。

    判据里最容易被写坏的一条就是它：拿检索范围判撤权，会把"三库搜一中一、
    另两个后来撤权"的答案连带屏蔽。摘要侧一旦这么写，用户看到的就是
    "会话越聊越短、摘要莫名消失"，而且日志里一条报错都没有。
    """
    emp = make_user()
    _summary_on(monkeypatch)
    conv_id = _seed(session_factory, emp["id"], [(
        "奖金怎么发", KEPT, [_source(KB_Y)],
        {"answer_mode": "grounded", "hit": True, "searched_kb_ids": [KB_X, KB_Y]},
    )])
    _revoke(monkeypatch)

    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]
    _ask(client, emp, "再问一句", conversation_id=conv_id)

    assert SUMMARY in _last_system(chat_env), "只命中 Y 的轮次因为「搜过 X」把整段摘要连坐了"


# ==================== 读侧的代价：不许把判定做成每请求全表扫 ====================


def test_conversation_without_summary_costs_no_scan(
    client, make_user, chat_env, session_factory, monkeypatch
):
    """没有摘要 ⇒ 一条查询都不许多。

    这条判定挂在**每个请求**上，而"没有摘要"是绝大多数会话的常态（开关默认关、
    而且要攒够触发轮数才有一段）。短路必须发生在碰数据库之前 —— 否则一个安全 fix
    顺手把每个请求的成本抬高一条查询，是披着防线的绩效 bug。
    这里直接把扫描函数换成会炸的版本：没被调用才算对。
    """
    def _boom(*args, **kwargs):
        raise AssertionError("没有摘要的会话不该发出覆盖范围扫描")

    emp = make_user()
    _summary_on(monkeypatch)
    monkeypatch.setattr(conversation_service, "_scan_covered_range_for_revoked_turn", _boom)
    conv_id = _seed(session_factory, emp["id"], [_x_turn()], summary=None)

    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]
    _ask(client, emp, "再问一句", conversation_id=conv_id)

    assert prompt.SUMMARY_HEADER not in _last_system(chat_env)


def test_summary_without_coverage_marker_is_not_injected(
    client, make_user, chat_env, session_factory, monkeypatch
):
    """有正文但没有 `summary_upto_id` ⇒ 覆盖范围未知 ⇒ 整段不拼（同样不扫库）。

    判不出来源的摘要不能拼进 system —— 这条路径的取舍方向和撤权时一致：
    少一段上下文，不多喂一段来路不明的正文。
    """
    def _boom(*args, **kwargs):
        raise AssertionError("覆盖范围未知的摘要不该去扫库")

    emp = make_user()
    _summary_on(monkeypatch)
    monkeypatch.setattr(conversation_service, "_scan_covered_range_for_revoked_turn", _boom)
    conv_id = _seed(session_factory, emp["id"], [_x_turn()])
    with session_factory() as db:
        db.get(Conversation, conv_id).summary_upto_id = None
        db.commit()
    _revoke(monkeypatch)

    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]
    _ask(client, emp, "再问一句", conversation_id=conv_id)

    assert SUMMARY not in _last_system(chat_env), "判不出来源的摘要仍被拼进 system"


def test_covered_range_scan_stops_at_first_hit(
    client, make_user, chat_env, session_factory, monkeypatch, caplog
):
    """扫描的代价必须是**有界**的：命中第一条就停，且日志只报条数不报正文。

    两段用例各钉一个数：10 轮覆盖范围里被撤的那轮排第一 ⇒ 只扫 1 行；
    排在最后 ⇒ 扫 10 行（这也是"干净会话"每请求要扫的行数 —— 摘要侧的成本上限）。
    """
    emp = make_user()
    _summary_on(monkeypatch)
    turns = [_x_turn()] + [
        ("第%d问" % i, "第%d答" % i, [_source(KB_Y)],
         {"answer_mode": "grounded", "hit": True, "searched_kb_ids": [KB_Y]})
        for i in range(2, 11)
    ]
    conv_id = _seed(session_factory, emp["id"], turns)      # 被撤的那一轮在最前
    _revoke(monkeypatch)
    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]

    with caplog.at_level(logging.WARNING, logger="app.services.conversation_service"):
        _ask(client, emp, "再问一句", conversation_id=conv_id)

    lines = [r.getMessage() for r in caplog.records if "conv=%s" % conv_id in r.getMessage()]
    assert any("扫描 1 条" in ln for ln in lines), (
        "命中第一条就停没生效（应只扫 1 行）：%s" % lines
    )
    for r in caplog.records:
        assert SECRET not in r.getMessage(), "被撤权的原文进了日志 —— 换个出口继续泄漏"

    # 被撤的那一轮挪到最后一条 ⇒ 扫满 10 行：这就是"干净会话"每请求的实际扫描行数
    caplog.clear()
    conv_id2 = _seed(session_factory, emp["id"], list(reversed(turns)))
    with caplog.at_level(logging.WARNING, logger="app.services.conversation_service"):
        _ask(client, emp, "再问一句", conversation_id=conv_id2)
    lines2 = [r.getMessage() for r in caplog.records if "conv=%s" % conv_id2 in r.getMessage()]
    assert any("扫描 10 条" in ln for ln in lines2), (
        "覆盖 10 轮的会话应当最多扫 10 行：%s" % lines2
    )


# ==================== 读侧只做压制，绝不改写库里的摘要 ====================


def test_suppression_never_rewrites_the_stored_summary(
    client, make_user, chat_env, session_factory, monkeypatch
):
    """🔴 被压制之后，**数据库里的 `conv.summary` 必须还是原文**。

    这是把安全 fix 做成数据灾难的那条线：摘要段是普通属性，
    判定期间一旦 `conv.summary = ""`（哪怕只是想"临时藏一下"），下一次 flush 就把
    脱敏结果**永久写进库**，恢复授权也拿不回来。回放侧早就为同一件事写过一段注释
    （`load_messages_for_display` 返回 dict 而不是改 ORM 对象），这里同理。
    """
    emp = make_user()
    _summary_on(monkeypatch)
    conv_id = _seed(session_factory, emp["id"], [_x_turn()])
    _revoke(monkeypatch)

    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]
    _ask(client, emp, "再问一句", conversation_id=conv_id)
    assert SUMMARY not in _last_system(chat_env), "前提没了：这条用例要审的是压制后的存库状态"

    with session_factory() as db:
        conv = db.get(Conversation, conv_id)
        assert conv.summary == SUMMARY, "摘要正文被改写进库了 —— 不可逆的数据丢失"
        assert conv.summary_upto_id is not None, "覆盖位置被动过"

    # 恢复授权后，那段摘要应当立刻重新可用（数据还在才能恢复）
    _revoke(monkeypatch, allow=(KB_X, KB_Y))
    _ask(client, emp, "再问一句", conversation_id=conv_id)
    assert SUMMARY in _last_system(chat_env), "恢复权限后摘要没能回来（说明存库被动过）"


# ==================== 三个拼摘要的提示词调用点都要接住 ====================


def _gen_calls(box: dict) -> list[dict]:
    judges = (graph_mod.ANALYZE_SYSTEM, graph_mod.EVALUATE_SYSTEM, graph_mod.DIRECT_SYSTEM)
    return [c for c in box["calls"] if c["system"] not in judges]


def _judge(calls: list[dict], where: str, *, allowed_summary: bool) -> None:
    assert calls, "%s：生成节点压根没被调用，这条用例落空了" % where
    for call in calls:
        if allowed_summary:
            assert SUMMARY in call["system"], "%s：有权时摘要没拼进 system" % where
        else:
            assert SECRET not in call["system"], "%s：仍在拼已撤权的摘要" % where


def test_rag_paths_screen_the_summary(
    client, make_user, chat_env, session_factory, monkeypatch
):
    """RAG 非流式 + RAG 流式：`rag_service._prepare` 那一个调用点覆盖这两条路。

    ⚠️ 这个用例**不碰 agent_env**：两个替身桩替的是同一个 `app.rag.llm.chat` 属性，
    同时挂上时后装的把前装的盖掉 —— 那样 RAG 侧的断言会静默落到 Agent 的桩上，
    红了也说不清是哪条路（拆成两个用例，比在一个用例里排桩优先级诚实）。

    每段都配一个"有权"的正向搭档（同一份会话形状、只把权限放回去）：
    有权时那一轮仍会经**历史**进 prompt，所以正向搭档只断言 system 里确有摘要段，
    免得 SECRET 从历史那侧混进来把两件事混成一件（历史那条路归 test_history_revocation.py）。
    """
    emp = make_user()
    _summary_on(monkeypatch)

    def seeded() -> int:
        return _seed(session_factory, emp["id"], [_x_turn(), _y_turn()])

    for allow_summary, where in ((False, "撤权"), (True, "有权")):
        _revoke(monkeypatch, allow=(KB_X, KB_Y) if allow_summary else (KB_Y,))
        chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]

        chat_env["calls"].clear()
        _ask(client, emp, "再问一句", conversation_id=seeded())
        _judge(chat_env["calls"], "RAG 非流式 " + where, allowed_summary=allow_summary)

        chat_env["calls"].clear()
        _stream(client, emp, seeded())
        _judge(chat_env["calls"], "RAG 流式 " + where, allowed_summary=allow_summary)


def test_agent_paths_screen_the_summary(
    client, make_user, agent_env, session_factory, monkeypatch
):
    """Agent 非流式 + Agent 流式：另外**两个**独立调用点（`answer` 与流式生成器）。

    流式那条历史在生成器里用**新 session** 取会话与摘要，是三个调用点里最容易漏的一个
    —— 响应头已经发出，漏掉它连个错误状态码都留不下。
    """
    emp = make_user()
    _summary_on(monkeypatch)

    def seeded() -> int:
        return _seed(session_factory, emp["id"], [_x_turn(), _y_turn()])

    for allow_summary, where in ((False, "撤权"), (True, "有权")):
        _revoke(monkeypatch, allow=(KB_X, KB_Y) if allow_summary else (KB_Y,))
        agent_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]

        agent_env["calls"].clear()
        body = client.post("/api/agent/chat",
                           json={"query": "再问一句", "conversation_id": seeded()},
                           headers=emp["headers"]).json()
        assert body["code"] == 0, body
        _judge(_gen_calls(agent_env), "Agent 非流式 " + where, allowed_summary=allow_summary)

        agent_env["calls"].clear()
        with client.stream("POST", "/api/agent/chat/stream",
                           json={"query": "再问一句", "conversation_id": seeded()},
                           headers=emp["headers"]) as resp:
            assert resp.status_code == 200
        _judge(_gen_calls(agent_env), "Agent 流式 " + where, allowed_summary=allow_summary)


# ==================== 写侧：刷新摘要时不许把被撤的轮次再折进去 ====================


def _seed_sliding_window(session_factory, user_id: int) -> int:
    """写侧用例的会话：第 1 轮引用 X（会被撤），第 2–4 轮引用 Y，全部还没进摘要。

    窗口 1 轮 / 触发 2 轮：接着问一句，第 1–4 轮就整体滑出窗口，
    `maybe_refresh_summary` 会在这一次追加后把它们压缩一遍。
    """
    return _seed(session_factory, user_id, [_x_turn(), _y_turn(), _y_turn(), _y_turn()],
                 summary=None)


def test_summary_refresh_after_revocation_skips_the_withdrawn_turn(
    client, make_user, chat_env, session_factory, monkeypatch
):
    """撤权之后的摘要刷新，输入里不许再有被撤的那一轮。

    读侧只压不写，写侧不筛的话这条防线会自己 decay：下一次刷新把同一批原文
    重新折进摘要，而新摘要正文里照样没有 kb id —— 读侧只能"整段不拼"，
    连它自己刚做干净的那段摘要一起废掉。
    """
    emp = make_user()
    _summary_on(monkeypatch, window=1, trigger=2)
    conv_id = _seed_sliding_window(session_factory, emp["id"])
    _revoke(monkeypatch)

    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]
    _ask(client, emp, "第5问：奖金", conversation_id=conv_id)

    assert chat_env["summaries"], "滑出窗口的轮次没攒够触发，写侧这条路根本没跑到"
    fed = chat_env["summaries"][0]
    assert SECRET not in fed, "被撤权的那一轮又被折进摘要了（写侧没筛）"
    assert "销售提成怎么算" not in fed, "问题与被撤的答案配不成对，整轮一起剔除"
    assert KEPT in fed, "有权的轮次被一起筛光了：写侧筛过头了"

    with session_factory() as db:
        conv = db.get(Conversation, conv_id)
        assert conv.summary_upto_id is not None, (
            "覆盖位置没推进：同一批被撤的轮次每次刷新都会被重扫一遍"
        )
        assert conv.summary_kb_ids == [KB_Y], (
            "被剔除的那一轮的库不该留在覆盖面上（它的正文没进摘要）"
        )

    # 覆盖面记下之后，这段摘要**可以照拼**：它的内容只由有权的轮次压出来，
    # 判据不再依赖"被撤的那几行消息还在不在"。从前这里只能整段不拼（按范围连坐），
    # 代价是这段会话的摘要永久失效 —— 那正是加覆盖面列要换掉的东西。
    _ask(client, emp, "第6问", conversation_id=conv_id)
    system = _last_system(chat_env)
    assert prompt.SUMMARY_HEADER in system, "覆盖面干净的摘要被一律不拼了"
    assert SECRET not in system, "拼上的摘要里仍带着被撤权的原文"


def test_summary_refresh_with_intact_access_still_folds_the_turn_in(
    client, make_user, chat_env, session_factory, monkeypatch
):
    """🔴 正向搭档：权限没变时，同一批轮次必须原样喂给摘要模型。

    少了这条，上一条会因为"写侧把摘要输入整个清空"而假绿 —— 那症状是摘要永久失效，
    比它要修的漏洞更糟。
    """
    emp = make_user()
    _summary_on(monkeypatch, window=1, trigger=2)
    conv_id = _seed_sliding_window(session_factory, emp["id"])
    _revoke(monkeypatch, allow=(KB_X, KB_Y))

    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]
    _ask(client, emp, "第5问：奖金", conversation_id=conv_id)

    assert chat_env["summaries"], "有权时摘要刷新不该被跳过"
    assert SECRET in chat_env["summaries"][0], "有权的轮次被写侧误筛了"
    assert "销售提成怎么算" in chat_env["summaries"][0]


def test_summary_refresh_skipped_when_owner_cannot_be_resolved(
    make_user, session_factory, monkeypatch, caplog
):
    """写侧判据拿不到"该按谁的权限判"时：**这次什么都不做**。

    判不了来源有两条折叠方向，都错得更难归因：折成"全都还有权"= 被撤的内容照样进摘要，
    折成"全都无权"= 整批材料静默遗忘（还顺手把 `summary_upto_id` 推进了，等于永久盖章
    "这几轮不必再总结"）。这里要的是第三条 —— 与摘要模型挂了同一个方向：字段不动、
    位置不推进、下一轮还会再试，并且**留一条能归因的 warning**。

    形状用"会话属主已不存在"造出来（注销/删号后残留的会话）。
    """
    orphan_user_id = 999_999        # 不存在于 users 表
    _summary_on(monkeypatch, window=1, trigger=2)
    conv_id = _seed(session_factory, orphan_user_id,
                    [_x_turn(), _y_turn(), _y_turn(), _y_turn()], summary=None)

    with caplog.at_level(logging.WARNING, logger="app.services.conversation_service"):
        with session_factory() as db:
            conversation_service.maybe_refresh_summary(db, db.get(Conversation, conv_id))
            db.commit()

    assert any("属主" in r.getMessage() for r in caplog.records), (
        "跳过刷新没有任何可归因的痕迹"
    )
    with session_factory() as db:
        conv = db.get(Conversation, conv_id)
        assert conv.summary is None, "判不了来源时不该写出摘要"
        assert conv.summary_upto_id is None, (
            "覆盖位置被推进 = 这批轮次永久不再进入任何摘要（静默遗忘）"
        )


# ==================== 覆盖面列：把"摘要出自哪些库"记下来 ====================
#
# 上面那批用例走的是**存量形状**（`summary_kb_ids is None`）：读侧只能回查覆盖范围。
# 那条路有两个改不掉的洞，都是"证据会消失"造成的：
#   · `_trim_messages` 把被撤的那一轮**永久删掉**之后，范围里再找不到证据 ⇒ 旧摘要重新拼上；
#   · `_summarize` 把旧摘要当原料合并 ⇒ 撤权前的表述跟着新摘要一直活下去。
# 下面这批钉的是记了覆盖面之后的形状：判定不再依赖消息行还在不在，
# 且**已知覆盖面时一条扫描都不许发**（`_no_scan` 把扫描换成会炸的替身）。


def _no_scan(monkeypatch) -> None:
    """覆盖面已知时，覆盖范围扫描一次都不该被调用。"""
    def _boom(*args, **kwargs):
        raise AssertionError("覆盖面已记在 summary_kb_ids 上，不该再扫消息表")

    monkeypatch.setattr(
        conversation_service, "_scan_covered_range_for_revoked_turn", _boom
    )


def _ask_until_summary(client, user, conv_id, box: dict, *, count: int) -> None:
    """接着问到攒出第 `count` 段摘要为止。

    窗口 1 轮 / 触发 2 轮时，一次刷新要再问 3 句（第 1 句滑出的还不够触发）。
    写死问几句会把用例绑在阈值上，红了说不清是判据坏了还是时机没到。
    """
    for _ in range(12):
        if len(box["summaries"]) >= count:
            return
        _ask(client, user, "再问一句", conversation_id=conv_id)
    raise AssertionError("问了 12 句仍没攒出第 %d 段摘要：窗口/触发阈值变了" % count)


def test_known_coverage_suppresses_without_scanning(
    client, make_user, chat_env, session_factory, monkeypatch
):
    """🔴 覆盖面里挂着被撤的库 ⇒ 整段不拼，**而且不扫消息表**。"""
    emp = make_user()
    _summary_on(monkeypatch, window=1, trigger=2)
    conv_id = _seed_sliding_window(session_factory, emp["id"])
    _revoke(monkeypatch, allow=(KB_X, KB_Y))
    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]
    _ask_until_summary(client, emp, conv_id, chat_env, count=1)

    with session_factory() as db:
        assert db.get(Conversation, conv_id).summary_kb_ids == [KB_X, KB_Y], (
            "写侧没把覆盖面记下来（读侧就只能继续依赖消息行还在不在）"
        )

    _revoke(monkeypatch)
    _no_scan(monkeypatch)
    _ask(client, emp, "再问一句", conversation_id=conv_id)
    assert prompt.SUMMARY_HEADER not in _last_system(chat_env), "已撤权的内容经摘要段进了 system"


def test_known_clean_coverage_is_injected_without_scanning(
    client, make_user, chat_env, session_factory, monkeypatch
):
    """🔴 正向搭档：覆盖面全是有权的库 ⇒ 照拼，同样不扫。

    少了这条，上一条会因为"摘要段根本不拼"而恒绿。
    """
    emp = make_user()
    _summary_on(monkeypatch, window=1, trigger=2)
    conv_id = _seed(session_factory, emp["id"], [_y_turn()] * 4, summary=None)
    _revoke(monkeypatch)          # X 从头到尾没给过权
    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]
    _ask_until_summary(client, emp, conv_id, chat_env, count=1)

    with session_factory() as db:
        assert db.get(Conversation, conv_id).summary_kb_ids == [KB_Y]

    _no_scan(monkeypatch)
    _ask(client, emp, "再问一句", conversation_id=conv_id)
    assert prompt.SUMMARY_HEADER in _last_system(chat_env), "干净的摘要被一律不拼了"


def test_coverage_survives_the_trim_that_deletes_its_evidence(
    client, make_user, chat_env, session_factory, monkeypatch
):
    """🔴 证据行被**永久删掉**之后，覆盖面仍然判得住 —— 这是加列要修的第一个洞。

    走真实的 `_trim_messages`（不是手工删行）：上限 8 条 ⇒ 最旧的那一轮（引用 X 的
    一问一答）被删。按范围回查的老路在这里会找不到证据，于是撤权前压出来的旧摘要
    重新拼进 system —— 防线自己 decay，而且一条报错都没有。
    """
    emp = make_user()
    _summary_on(monkeypatch, window=1, trigger=2)
    conv_id = _seed_sliding_window(session_factory, emp["id"])
    _revoke(monkeypatch, allow=(KB_X, KB_Y))
    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]
    _ask_until_summary(client, emp, conv_id, chat_env, count=1)

    monkeypatch.setattr(settings, "CONVERSATION_MAX_MESSAGES", 8)
    with session_factory() as db:
        conversation_service._trim_messages(db, db.get(Conversation, conv_id))
        db.commit()
    with session_factory() as db:
        msgs = db.get(Conversation, conv_id).messages
        assert len(msgs) == 8, "裁剪没真删（这条用例的前提没了）"
        assert all(
            KB_X not in [s.get("knowledge_base_id") for s in (m.sources or [])]
            for m in msgs
        ), "引用 X 的证据行还在：这条用例要审的正是它被删掉之后"

    _revoke(monkeypatch)
    _no_scan(monkeypatch)
    _ask(client, emp, "再问一句", conversation_id=conv_id)
    assert prompt.SUMMARY_HEADER not in _last_system(chat_env), (
        "证据行被裁剪删掉后，撤权前的旧摘要又拼上了（覆盖面没跟着摘要活下来）"
    )


def test_legacy_coverage_is_backfilled_and_then_needs_no_scan(
    client, make_user, chat_env, session_factory, monkeypatch
):
    """存量行（`summary_kb_ids is None`）：下一次刷新时把旧覆盖面**回填**出来。

    不回填就会漏：新批次只碰 Y，若直接把覆盖面写成 [Y]，旧摘要里 X 的表述
    就从此判不出来 —— 加列反而给存量会话开了一个新洞。
    """
    emp = make_user()
    _summary_on(monkeypatch, window=1, trigger=2)
    conv_id = _seed(session_factory, emp["id"],
                    [_x_turn(), _y_turn(), _y_turn(), _y_turn()])   # 存量：有正文、无覆盖面
    _revoke(monkeypatch, allow=(KB_X, KB_Y))
    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]
    _ask_until_summary(client, emp, conv_id, chat_env, count=1)

    assert SUMMARY in chat_env["summaries"][0], "有权时旧摘要不该被丢弃"
    with session_factory() as db:
        assert db.get(Conversation, conv_id).summary_kb_ids == [KB_X, KB_Y], (
            "旧覆盖范围里的 X 没被回填进覆盖面"
        )

    _revoke(monkeypatch)
    _no_scan(monkeypatch)
    _ask(client, emp, "再问一句", conversation_id=conv_id)
    assert prompt.SUMMARY_HEADER not in _last_system(chat_env), "回填之后仍判不住撤权"


def test_empty_coverage_is_known_not_unknown(
    client, make_user, chat_env, session_factory, monkeypatch
):
    """🔴 `[]` 是"查过、不触碰任何库"，不是"没查过" —— 空覆盖面照样拼、照样不扫。

    把 `[]` 当未知（`if not conv.summary_kb_ids:`）会让所有"库里没有"轮次压出来的
    摘要永久退回扫描路；写成 `None` 更糟：整段不拼。
    顺带钉住写侧同一条口径：`searched_kb_ids` 是检索范围，**不是引用**。
    """
    emp = make_user()
    _summary_on(monkeypatch, window=1, trigger=2)
    no_evidence = (
        "库里有没有提成制度", "知识库中没有找到相关内容。", [],
        {"answer_mode": "no_evidence", "hit": False, "searched_kb_ids": [KB_X, KB_Y]},
    )
    conv_id = _seed(session_factory, emp["id"], [no_evidence] * 4, summary=None)
    _revoke(monkeypatch)
    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]
    _ask_until_summary(client, emp, conv_id, chat_env, count=1)

    with session_factory() as db:
        assert db.get(Conversation, conv_id).summary_kb_ids == [], (
            "没引用任何库的轮次被记成了「搜过的库」"
        )

    _no_scan(monkeypatch)
    _ask(client, emp, "再问一句", conversation_id=conv_id)
    assert prompt.SUMMARY_HEADER in _last_system(chat_env), "空覆盖面被当成未知/无权了"


def test_suppressed_previous_summary_is_not_fed_back_into_the_merge(
    client, make_user, chat_env, session_factory, monkeypatch
):
    """🔴 旧摘要此刻该被压制 ⇒ **不许当 `previous` 喂回模型**，改为从筛过的轮次重建。

    这是加列要修的第二个洞：`_summarize` 会把已有摘要一起合并，所以只筛新轮次的话，
    撤权前的表述会跟着每一次合并活下去 —— 而新摘要的覆盖面是干净的，读侧从此再也拦不住。
    """
    emp = make_user()
    _summary_on(monkeypatch, window=1, trigger=2)
    conv_id = _seed_sliding_window(session_factory, emp["id"])
    _revoke(monkeypatch, allow=(KB_X, KB_Y))
    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]
    _ask_until_summary(client, emp, conv_id, chat_env, count=1)

    _revoke(monkeypatch)                       # 撤 X：上一段摘要此刻对属主已该被压制
    _ask_until_summary(client, emp, conv_id, chat_env, count=2)

    second = chat_env["summaries"][1]
    assert "已有摘要" not in second, "被抑制的旧摘要又当合并原料喂回去了"
    assert "摘要 v1" not in second, "旧摘要正文进了合并输入"
    assert "再问一句" in second, "重建时把有权的新轮次也一起丢了"
    with session_factory() as db:
        assert db.get(Conversation, conv_id).summary_kb_ids == [KB_Y], (
            "新摘要不再含旧摘要的内容，覆盖面却还挂着旧摘要的 X"
        )


def test_intact_previous_summary_is_still_merged_and_coverage_kept(
    client, make_user, chat_env, session_factory, monkeypatch
):
    """🔴 正向搭档：权限没变时旧摘要照旧合并，覆盖面取**并集**而不是被新批次替换。

    少了这条，上一条会因为"写侧一律丢弃旧摘要"而假绿 —— 那症状是摘要每批都从头重压，
    早期内容凭空消失；并集写成替换则是另一个方向的假绿：旧覆盖面被悄悄抹掉。
    """
    emp = make_user()
    _summary_on(monkeypatch, window=1, trigger=2)
    conv_id = _seed_sliding_window(session_factory, emp["id"])
    _revoke(monkeypatch, allow=(KB_X, KB_Y))
    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]
    _ask_until_summary(client, emp, conv_id, chat_env, count=1)
    _ask_until_summary(client, emp, conv_id, chat_env, count=2)

    second = chat_env["summaries"][1]
    assert "已有摘要" in second and "摘要 v1" in second, "有权时旧摘要没被合并进去"
    with session_factory() as db:
        assert db.get(Conversation, conv_id).summary_kb_ids == [KB_X, KB_Y], (
            "新批次只碰 Y，覆盖面就被替换成 [Y] 了（旧摘要里的 X 从此判不出来）"
        )


def test_admin_owner_still_records_coverage(
    client, make_user, chat_env, session_factory, monkeypatch
):
    """管理员属主（`allowed is None`）也要记覆盖面 —— 否则日后降权时它是空白。

    不受限只意味着"此刻不必判"，不意味着"这段摘要没有出处"。
    """
    admin = make_user("admin")
    _summary_on(monkeypatch, window=1, trigger=2)
    conv_id = _seed_sliding_window(session_factory, admin["id"])
    chat_env["results"] = [_hit(KB_Y, PUBLIC, chunk_id=2)]
    _ask_until_summary(client, admin, conv_id, chat_env, count=1)

    with session_factory() as db:
        assert db.get(Conversation, conv_id).summary_kb_ids == [KB_X, KB_Y]
