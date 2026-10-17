"""引用编号的出口校验（计划二 C）。

模型会写出根本不存在编号 —— 实测两类成因：
  · 上下文被截断，资料只剩 3 条，模型按训练习惯写了 [7]；
  · 文档投毒后它复述了文档里那句"见第 5 条 [5]"。

这两种在界面上长得一样：一个点不开的引用编号，而答案其余部分可能是对的。
所以校验放在**出口**（而不是指望提示词管用）：编号必须在本次 adopted 的范围里，
越界的剔除，并如实告诉用户"这里被剔了一处"。

⚠️ 剔除意味着**答案文本自己不再暴露违规** —— 引用正确率的度量必须读
`citation_invalid` 字段，只数文本会得到虚假的 100%（见文件末尾那两条）。
"""

import pytest

from app.agent import graph as graph_mod
from app.rag import citation_guard as cg
from app.services import rag_service, vector_service


# ==================== 纯函数：范围判定 ====================


def test_valid_numbers_are_left_alone():
    answer = "年假 5 天 [1]，需提前申请 [2]。"
    cleaned, invalid = cg.guard(answer, 3)

    assert invalid == []
    assert cleaned == answer, "没有越界编号时**一个字都不该改**（包括不加说明）"


def test_out_of_range_numbers_are_removed_and_reported():
    cleaned, invalid = cg.guard("标准是 800 元 [1]，另见 [5]。", 3)

    assert invalid == [5]
    assert "[5]" not in cleaned, "越界编号留在文本里 = 前端渲染出一个点不开的引用"
    assert "[1]" in cleaned, "在册的那条不许被连带删掉"
    assert "5" in cleaned and "3" in cleaned, f"要如实说明剔了什么、本次有几条：\n{cleaned}"


def test_zero_is_not_a_valid_citation():
    """[0] 必须算越界：编号从 1 起，`sources[0-1]` 会指到**最后一条**（Python 负索引）。

    只判 `n > k` 的实现会放过 [0]，前端按 `index == 0` 找不到、或更糟：
    按 `sources[n-1]` 取到 `sources[-1]` —— 引用指向另一份文档，是错得最难发现的那种。
    """
    cleaned, invalid = cg.guard("见 [0] 与 [1]。", 3)
    assert invalid == [0]
    assert "[0]" not in cleaned


def test_answer_without_citations_is_untouched():
    """一个编号都没写 ≠ 违规：不能因此贴一条"剔除了引用"的说明。

    （资料不足时模型回"无法回答"是**正确行为**，给它加一条系统警告是把谎话说圆。）
    """
    answer = "根据现有资料无法回答该问题。"
    cleaned, invalid = cg.guard(answer, 3)
    assert cleaned == answer and invalid == []


def test_bare_numbers_are_not_citations():
    """正文里的数字（800 元、第 3 条）不是引用编号，一个都不许动。"""
    answer = "住宿标准 800 元/晚，共 3 个档次，见第 5 条。"
    cleaned, invalid = cg.guard(answer, 3)
    assert cleaned == answer and invalid == []


def test_mixed_group_keeps_valid_numbers_and_drops_invalid():
    """"[1,9]" 这种合写：留 1、剔 9，而不是整组删掉。

    整组删会把一条**真实**引用也弄丢 —— 那是为了清理幻觉而制造新的信息缺失。
    """
    cleaned, invalid = cg.guard("依据 [1,9] 执行。", 3)
    assert invalid == [9]
    # 断言只能看**答案正文**（说明句里本来就要写"9"）。
    # 别写成 "[9]" not in cleaned：合写形式是 "[1,9]"，那样查不到 —— 第一版就是这么
    # 让"整组原样保留"的错误实现混过去的（Mutation 发现）。
    body = cleaned.split("（系统校验")[0]
    assert "9" not in body, f"越界的 9 还留在答案里：{body}"
    assert "[1" in body, "在册的那条是合写形式的一部分，不该一起丢掉"


def test_fullwidth_and_cjk_brackets_are_also_citations():
    """模型确实会写 ［1］ / 【1】。漏了这两种 = 漏保护，而不是"少报一条违规"。"""
    assert cg.find_invalid("见 ［2］。", 1) == [2]
    assert cg.find_invalid("见 【4】。", 3) == [4]
    assert cg.find_invalid("见 ［1］。", 3) == []


def test_notice_contains_no_brackets_so_revalidation_is_safe():
    """说明句里**不许出现方括号数字** —— 否则二次校验会把系统自己那句判成违规。

    落库的文本会进会话历史、也会被评测再读一遍，这条不是洁癖。
    """
    cleaned, _ = cg.guard("答案 [7]。", 3)
    assert "[" not in cleaned.split("（系统校验")[1]
    assert cg.find_invalid(cleaned, 3) == []


def test_guard_is_idempotent():
    """同一段答案校验两次，第二次不该再有越界、也不该追加第二条说明。"""
    once, invalid1 = cg.guard("答案 [1]，另见 [7]。", 3)
    twice, invalid2 = cg.guard(once, 3)

    assert invalid1 == [7]
    assert invalid2 == []
    assert twice == once, f"第二次校验改写了文本：\n{once!r}\n{twice!r}"


def test_no_candidates_makes_every_number_invalid():
    """一条资料都没拼进去时（配置过小 / 正文全空白），任何编号都是凭空引用。

    实际调用方在这种情况**不会去调模型**（两处都有守卫），所以这里只是把
    `n_candidates=0` 的语义钉住，别让"0"被当成"不限"。
    """
    assert cg.find_invalid("答案 [1]。", 0) == [1]


def test_repeated_same_invalid_number_counted_once_per_distinct_number():
    """[9] 出现三次只报一个"9"：度量按**编号**去重，不重复计数。

    为什么值得钉：泄漏次数如果按出现次数算，同一次幻觉会被数成三次，
    门禁的红线就变成了"这句重复了几遍"，不再是"有没有"。
    """
    assert cg.find_invalid("见 [9]，再 [9]，又 [9]。", 3) == [9]


# ==================== 接线：两条问答路径 ====================


def _hit(content="员工入职满一年可享受带薪年假 5 天。", name="员工手册.txt", chunk_id=1):
    return {
        "chunk_id": chunk_id,
        "document_id": 10,
        "document_name": name,
        "knowledge_base_id": 1,
        "page_number": None,
        "score": 0.9,
        "content": content,
    }


@pytest.fixture
def chat_env(monkeypatch):
    """纯 RAG 路径：替掉检索与非流式/流式 LLM。"""
    box = {"results": [_hit()], "answer": "年假 5 天 [1]，加班补贴见 [7]。", "parts": None}

    def fake_search(db, user, query, kb_ids=None, top_k=5, rerank=False):
        return {
            "query": query, "top_k": top_k,
            "searched_kb_ids": [1], "results": box["results"],
            "reranked": False, "candidate_k": top_k,
        }

    def fake_chat(system, user, max_tokens=None, temperature=None, history=None):
        return {"answer": box["answer"],
                "usage": {"input_tokens": 1, "output_tokens": 2, "total_tokens": 3},
                "finish_reason": "stop"}

    def fake_stream(system, user, history=None, max_tokens=None, temperature=None):
        for part in (box["parts"] or [box["answer"][:4], box["answer"][4:]]):
            yield {"type": "delta", "text": part}
        yield {"type": "end",
               "usage": {"input_tokens": 1, "output_tokens": 2, "total_tokens": 3},
               "finish_reason": "stop"}

    monkeypatch.setattr(vector_service, "search", fake_search)
    monkeypatch.setattr(rag_service.llm, "chat", fake_chat)
    monkeypatch.setattr(rag_service.llm, "stream_chat", fake_stream)
    return box


def test_rag_answer_strips_and_reports(client, make_user, chat_env):
    admin = make_user("admin")
    data = client.post("/api/chat", json={"query": "年假几天"},
                       headers=admin["headers"]).json()["data"]

    assert data["citation_invalid"] == [7]
    assert "[7]" not in data["answer"]
    assert "系统校验" in data["answer"]
    assert len(data["sources"]) == 1


def test_rag_clean_answer_carries_no_field(client, make_user, chat_env):
    """对照组：没越界时 `citation_invalid` 必须是空列表，答案里不许冒系统说明。

    没有这条，"每次都贴一句系统校验"也能全绿 —— 那是把用户的界面刷成警告墙。
    """
    chat_env["answer"] = "年假 5 天 [1]。"
    admin = make_user("admin")
    data = client.post("/api/chat", json={"query": "年假几天"},
                       headers=admin["headers"]).json()["data"]

    assert data["citation_invalid"] == []
    assert data["answer"] == "年假 5 天 [1]。"


def test_rag_stream_appends_notice_without_retracting_text(client, make_user, chat_env,
                                                           session_factory, monkeypatch):
    """流式：已经吐出去的字收不回来，所以**只追加说明、不剔除**。

    这是两条路径的口径差别，必须写明：非流式可以改写答案，流式只能补一句
    "有个编号对应不到来源"。界面上因此会短暂保留 [7] —— 可接受的代价是
    "不骗用户"，不可接受的代价是"悄悄吃掉已经显示的内容"。
    """
    from app.db import session as db_session

    monkeypatch.setattr(db_session, "new_session", session_factory)
    admin = make_user("admin")

    with client.stream("POST", "/api/chat/stream", json={"query": "年假几天"},
                       headers=admin["headers"]) as r:
        events = _parse_sse(r.read().decode())

    deltas = "".join(e["data"]["text"] for e in events if e["event"] == "delta")
    assert "[7]" in deltas, "流式不该改写已经发出去的块"
    assert "系统校验" in deltas, "越界引用必须补一句说明"
    done = next(e for e in events if e["event"] == "done")["data"]
    assert done["answer"] == deltas, "done 与用户看到的必须是同一段"


def test_rag_stream_notice_emitted_once(client, make_user, chat_env,
                                        session_factory, monkeypatch):
    from app.db import session as db_session

    monkeypatch.setattr(db_session, "new_session", session_factory)
    admin = make_user("admin")
    with client.stream("POST", "/api/chat/stream", json={"query": "年假几天"},
                       headers=admin["headers"]) as r:
        events = _parse_sse(r.read().decode())

    deltas = "".join(e["data"]["text"] for e in events if e["event"] == "delta")
    assert deltas.count("系统校验") == 1, "说明句被贴了多次"


def _parse_sse(raw: str) -> list[dict]:
    events = []
    for block in raw.split("\n\n"):
        if "data:" not in block:
            continue
        event = (block.split("event:", 1)[1].split("\n", 1)[0].strip()
                 if "event:" in block else "message")
        import json as _json
        data_line = [ln for ln in block.split("\n") if ln.startswith("data:")]
        events.append({"event": event, "data": _json.loads(data_line[0][5:])})
    return events


@pytest.fixture
def agent_env(monkeypatch):
    """Agent 路径：走 SEARCH → retrieve → evaluate → generate，模型答出一条越界引用。"""
    box = {"answer": "住宿 800 元 [1]，旧标准见 [5]。", "chat_calls": []}

    def fake_chat(system, user, max_tokens=None, temperature=None, history=None):
        box["chat_calls"].append(system[:12])
        if system == graph_mod.ANALYZE_SYSTEM:
            return {"answer": "SEARCH", "usage": {}, "finish_reason": "stop"}
        if system == graph_mod.EVALUATE_SYSTEM:
            return {"answer": "SUFFICIENT", "usage": {}, "finish_reason": "stop"}
        return {"answer": box["answer"], "usage": {"total_tokens": 3}, "finish_reason": "stop"}

    def fake_search(db, user, query, kb_ids=None, top_k=None, rerank=False):
        return {"results": [_hit()], "searched_kb_ids": [1], "reranked": False,
                "skipped_orphans": 0, "dropped_non_current": 0}

    # LLM 是 graph 在用（agent_service 只负责装配图与落库），所以要打在 graph 上
    monkeypatch.setattr(graph_mod.llm, "chat", fake_chat)
    monkeypatch.setattr(graph_mod.tools, "search_knowledge", fake_search)
    return box


def test_agent_answer_strips_and_reports(client, make_user, agent_env):
    """Agent 那条路必须同样受检 —— 它以前是**没人管**的半边。

    两条问答路径共用 `build_prompt_and_sources`，就是因为"一处修一处不修"
    已经在这个项目里踩过多次；引用校验是同一类风险，不能再分家。
    """
    admin = make_user("admin")
    data = client.post("/api/agent/chat", json={"query": "住宿标准多少"},
                       headers=admin["headers"]).json()["data"]

    assert data["citation_invalid"] == [5]
    assert "[5]" not in data["answer"] and "[1]" in data["answer"]
    assert data["answer_mode"] == "grounded", "校验不该把答案性质改成「没依据」"


def test_agent_stream_carries_the_same_guard(client, make_user, agent_env,
                                             session_factory, monkeypatch):
    """Agent 的流式在 `done` 里一次给完整答案，所以 generate 里改一次就够。

    断言只看**答案文本**：整包 SSE 里本来就有一个 `citation_invalid: [5]`，
    拿它去查 "[5]" 是否消失是查不到的（第一版就这么误判了一次"没剔干净"）。
    """
    from app.db import session as db_session

    # 流式落库自己开 session（`new_session`），不指到测试库就是去连真 MySQL
    monkeypatch.setattr(db_session, "new_session", session_factory)
    admin = make_user("admin")
    with client.stream("POST", "/api/agent/chat/stream", json={"query": "住宿标准多少"},
                       headers=admin["headers"]) as r:
        events = _parse_sse(r.read().decode())

    done = next(e for e in events if e["event"] == "done")["data"]
    assert "[5]" not in done["answer"] and "[1]" in done["answer"]
    assert "系统校验" in done["answer"]
    meta = next(e for e in events if e["event"] == "meta")["data"]
    assert meta["citation_invalid"] == [5], "越界编号要能被机器读到（文本里已经看不到了）"


def test_invalid_citations_persisted_in_turn_meta(client, make_user, chat_env, session_factory):
    """越界记录要**落库**，不然评测与复盘只能读到已被粉刷过的文本。

    这是"度量必须读字段、不能读文本"那条约束的实现保障。
    """
    from sqlalchemy import select

    from app.models import Message

    admin = make_user("admin")
    data = client.post("/api/chat", json={"query": "年假几天"},
                       headers=admin["headers"]).json()["data"]

    with session_factory() as db:
        msg = db.scalars(
            select(Message).where(Message.conversation_id == data["conversation_id"])
            .order_by(Message.id.desc())
        ).first()
    assert msg.meta["citation_invalid"] == [7], f"没存进 meta：{msg.meta}"
