"""Phase 7 重排的测试。

重排真正的风险**不在"排得准不准"**（那是模型的事），而在工程行为：
  失败能不能降级？开关能不能回退？候选数对不对？上游返回越界下标会不会错位到别的文档？
所以下面的用例几乎都在盯这些，而不是盯分数。

三条外部依赖全部替掉：embedding、Milvus、reranker —— 一次真实请求都不打。
**唯一的例外是最后一节**（代理环境）：它只替出网那一步，因为要测的故障发生在
`httpx.Client()` 构造期间，替掉 `httpx.post` 就恰好把它绕过去了。
"""

import importlib
import os
from types import SimpleNamespace

import httpx
import pytest

from app.config import settings
from app.core.exceptions import AppException
from app.core.response import ErrorCode
from app.rag import reranker
from app.services import vector_service

# search() 内部只把 user 用于日志和算权限范围；权限那步在本文件被 mock 掉了，
# 所以这里给个带 username 的占位对象就够（传 None 会挂在日志那一行）。
_USER = SimpleNamespace(username="tester")


@pytest.fixture(autouse=True)
def _default_rerank_endpoint(monkeypatch):
    """整个模块默认给一个合法的 base URL，用例不去读机器上的 .env。

    不钉住它的后果是「本地全绿、CI 首跑就红」：`_endpoint()` 会拼出相对路径
    `"/rerank"`，httpx 取 cookie 时把这个 URL 交给 `urllib.request`，urllib 只认
    带 scheme 的绝对 URL，抛 `ValueError: unknown url type: '/rerank'` ——
    报错点隔了一个库，看不出真正原因是没配地址。2026-11-21 第一次 CI 的现场。

    这是**模块级**默认而不是全仓默认：其它模块碰到重排都是把 `rerank()` 整个函数
    打桩，根本不经过这条路径。要测「地址没配」的用例自己覆盖成空值。
    """
    monkeypatch.setattr(settings, "EMBEDDING_BASE_URL", "https://rerank.test/v1")


def _hit(chunk_id: int, score: float, name: str = "员工手册.txt") -> dict:
    return {
        "chunk_id": chunk_id,
        "document_id": 1,
        "document_name": name,
        "knowledge_base_id": 1,
        "page_number": None,
        "score": score,
        "content": "候选正文 %d" % chunk_id,
    }


@pytest.fixture
def env(monkeypatch):
    """把检索链路上的外部依赖全部替掉，只留重排的编排逻辑。"""
    box: dict = {"candidate_k": [], "rerank": [], "results": [], "order": [], "error": None}

    monkeypatch.setattr(vector_service, "_resolve_search_scope", lambda db, user, kb_ids: [1])
    monkeypatch.setattr(
        vector_service.embedding, "embed_query", lambda q: [0.0] * settings.EMBEDDING_DIM
    )

    def fake_milvus(vec, scope, k):
        box["candidate_k"].append(k)
        return []

    def fake_hydrate(db, hits):
        # _hydrate 返回 (结果, 孤儿数, 非现行数)。非现行数在本文件恒为 0 ——
        # 时效行为由 tests/test_hydrate_freshness.py 拿**真实** _hydrate 覆盖，
        # 这里只测重排编排，不该顺手把时效也"测"一遍（那会变成两边都在测替身）。
        return (
            [dict(r) for r in box["results"]],
            box.get("skipped_orphans", 0),
            box.get("dropped_non_current", 0),
        )

    def fake_keyword_recall(db, query, scope, limit):
        # 关键词路（混合检索）在本文件被替成空路：这里测的是**重排的编排逻辑**，
        # 混合检索的融合有自己的专门测试（tests/test_hybrid.py）。
        # 替成空的另一个硬理由：本文件多个用例传的是 db=None 占位（依赖全被 mock），
        # 真跑关键词路会去碰 db。
        return []

    def fake_rerank(query, documents, top_n):
        box["rerank"].append({"query": query, "docs": documents, "top_n": top_n})
        if box["error"] is not None:
            raise box["error"]
        return box["order"]

    monkeypatch.setattr(vector_service.vector_store, "search", fake_milvus)
    monkeypatch.setattr(vector_service, "_hydrate", fake_hydrate)
    monkeypatch.setattr(vector_service, "_keyword_recall", fake_keyword_recall)
    monkeypatch.setattr(vector_service.reranker, "rerank", fake_rerank)
    return box


# ==================== 正常重排 ====================


def test_rerank_reorders_and_keeps_vector_score(env):
    """按 reranker 给的顺序重排，并把原向量分数留在 vector_score 里（便于对比）。"""
    env["results"] = [_hit(1, 0.90), _hit(2, 0.50), _hit(3, 0.40)]
    env["order"] = [(2, 0.99), (0, 0.70), (1, 0.01)]

    out = vector_service.search(None, _USER, "年假可以休几天", top_k=3, rerank=True)

    assert out["reranked"] is True
    assert [r["chunk_id"] for r in out["results"]] == [3, 1, 2]      # 新顺序
    top = out["results"][0]
    assert top["score"] == 0.99               # score 换成相关性分数
    assert top["vector_score"] == 0.40        # 原向量分数保留
    assert env["rerank"][0]["query"] == "年假可以休几天"
    assert env["rerank"][0]["docs"] == ["候选正文 1", "候选正文 2", "候选正文 3"]


def test_rerank_uses_candidate_k_for_recall_and_trims_to_top_k(env):
    """两段式：Milvus 收到的是 RAG_CANDIDATE_K（多召回），最终只返回 top_k 条。"""
    env["results"] = [_hit(i, 0.5) for i in range(1, 8)]
    env["order"] = [(3, 0.9), (0, 0.8), (1, 0.7), (2, 0.6), (4, 0.5)]

    out = vector_service.search(None, _USER, "q", top_k=2, rerank=True)

    assert env["candidate_k"] == [settings.RAG_CANDIDATE_K]   # 多召回
    assert len(out["results"]) == 2                            # 精排后再截断
    assert env["rerank"][0]["top_n"] == 2


# ==================== 降级与开关 ====================


def test_rerank_failure_degrades_to_vector_order(env):
    """🔴 重排服务挂了**不能把问答搞失败** —— 退回向量分数顺序继续。"""
    env["results"] = [_hit(1, 0.90), _hit(2, 0.50)]
    env["error"] = AppException(ErrorCode.EMBEDDING_ERROR, "重排服务调用失败，请稍后重试")

    out = vector_service.search(None, _USER, "q", top_k=2, rerank=True)

    assert out["reranked"] is False
    assert [r["chunk_id"] for r in out["results"]] == [1, 2]   # 向量顺序，没乱
    assert "vector_score" not in out["results"][0]             # 没重排就不加这个字段


def test_rerank_returns_nothing_also_degrades(env):
    env["results"] = [_hit(1, 0.9), _hit(2, 0.5)]
    env["order"] = []

    out = vector_service.search(None, _USER, "q", top_k=2, rerank=True)
    assert out["reranked"] is False
    assert [r["chunk_id"] for r in out["results"]] == [1, 2]


def test_global_switch_off_skips_rerank(env, monkeypatch):
    """总开关关掉 → 即使调用方要求重排也不排，且不做多召回。"""
    monkeypatch.setattr(settings, "RAG_RERANK_ENABLED", False)
    env["results"] = [_hit(1, 0.9), _hit(2, 0.5)]

    out = vector_service.search(None, _USER, "q", top_k=2, rerank=True)

    assert env["rerank"] == []
    assert out["reranked"] is False
    assert env["candidate_k"] == [2]        # 候选数 = top_k


def test_default_search_does_not_rerank(env):
    """/api/search 的默认行为：纯向量检索（这样才好和重排对比）。"""
    env["results"] = [_hit(1, 0.9), _hit(2, 0.5)]

    out = vector_service.search(None, _USER, "q", top_k=2)

    assert env["rerank"] == []
    assert out["reranked"] is False
    assert env["candidate_k"] == [2]


def test_single_candidate_skips_rerank(env):
    """只有一条候选时排序无意义，不必白花一次调用。"""
    env["results"] = [_hit(1, 0.9)]

    out = vector_service.search(None, _USER, "q", top_k=5, rerank=True)

    assert env["rerank"] == []
    assert out["reranked"] is False
    assert len(out["results"]) == 1


def test_empty_results_never_calls_rerank(env):
    env["results"] = []
    out = vector_service.search(None, _USER, "q", top_k=5, rerank=True)
    assert env["rerank"] == []
    assert out["results"] == []


def test_empty_scope_response_shape_is_complete(env, monkeypatch):
    """没有可访问的库时，返回结构里也要有 reranked/candidate_k（形状一致）。"""
    monkeypatch.setattr(vector_service, "_resolve_search_scope", lambda db, user, kb_ids: [])
    out = vector_service.search(None, _USER, "q", top_k=5, rerank=True)
    assert out["results"] == []
    assert out["reranked"] is False
    assert out["candidate_k"] == 0


# ==================== reranker 模块本身 ====================


def test_reranker_without_key_raises_before_request(monkeypatch):
    """没配 EMBEDDING_API_KEY 时要在**发请求之前**就抛 50007。

    这条守卫正是下面几条用例必须显式塞 key 的原因：它跑在 `httpx.post` 之前，
    只替网络层而不配 key，测的就不是同一条路径了。
    """
    monkeypatch.setattr(settings, "EMBEDDING_API_KEY", "")

    def must_not_be_called(*a, **kw):
        raise AssertionError("没配 key 时不该发出请求")

    monkeypatch.setattr(reranker.httpx, "post", must_not_be_called)
    with pytest.raises(AppException) as exc:
        reranker.rerank("q", ["d"], top_n=1)
    assert exc.value.code == ErrorCode.EMBEDDING_ERROR
    # ⚠️ 必须断言**消息**而不只是错误码：rerank 里是 `except Exception` 统一包装，
    # 守卫被删掉时 AssertionError 也会被包成 50007，只比 code 的用例会假绿
    # （实测过：去掉守卫后本用例仍然绿，加上这条断言才变红）。
    assert exc.value.message == "未配置 EMBEDDING_API_KEY"


@pytest.mark.parametrize("blank", ["", "   "])
def test_reranker_without_base_url_raises_a_config_error(monkeypatch, blank):
    """没配 EMBEDDING_BASE_URL 时要报**配置错误**，不能让相对 URL 自己炸在 httpx 里。

    空串和纯空白都要判：「配了一堆空格」和「没配」在配置层面是同一件事，
    只看 `if not ...` 会漏掉后者，而它拼出来的同样是相对路径。

    会红的生产改动：删掉 `_endpoint()` 里的判空（或改成不 strip 的判断）。
    删判空后真正抛出来的是 `ValueError: unknown url type: '/rerank'`，会被
    `except Exception` 包成一句模糊的「重排服务调用失败」—— 所以这里必须断言
    **消息**而不只是错误码，理由与上一条用例完全一样：只比 code 会假绿。
    """
    monkeypatch.setattr(settings, "EMBEDDING_API_KEY", "test-key")
    monkeypatch.setattr(settings, "EMBEDDING_BASE_URL", blank)

    def must_not_be_called(*a, **kw):
        raise AssertionError("地址没配时不该发出请求")

    monkeypatch.setattr(reranker.httpx, "post", must_not_be_called)
    with pytest.raises(AppException) as exc:
        reranker.rerank("q", ["d"], top_n=1)
    assert exc.value.code == ErrorCode.EMBEDDING_ERROR
    assert exc.value.message == "未配置 EMBEDDING_BASE_URL"


def test_reranker_skips_out_of_range_index(monkeypatch):
    """上游返回越界下标必须跳过 —— 硬用会把分数按到别的文档上。"""
    monkeypatch.setattr(settings, "EMBEDDING_API_KEY", "test-key")

    class _Resp:
        status_code = 200

        @staticmethod
        def json():
            return {"results": [{"index": 0, "relevance_score": 0.9},
                                {"index": 9, "relevance_score": 0.8}]}

    monkeypatch.setattr(reranker.httpx, "post", lambda *a, **kw: _Resp())
    got = reranker.rerank("q", ["只有一个文档"], top_n=2)
    assert got == [(0, 0.9)]


def test_reranker_maps_http_error_without_leaking_details(monkeypatch):
    monkeypatch.setattr(settings, "EMBEDDING_API_KEY", "test-key")

    class _Resp:
        status_code = 400
        text = '{"code":20012,"message":"Model does not exist"}'

    monkeypatch.setattr(reranker.httpx, "post", lambda *a, **kw: _Resp())
    with pytest.raises(AppException) as exc:
        reranker.rerank("q", ["d"], top_n=1)

    assert exc.value.code == ErrorCode.EMBEDDING_ERROR
    assert exc.value.message == "重排服务调用失败，请稍后重试"   # 一句话，不带上游原文
    for leak in ("Model does not exist", "20012", "api.siliconflow", "http"):
        assert leak not in exc.value.message


def test_reranker_wraps_network_error(monkeypatch):
    # 没配 key 时这条是**假绿**：守卫抛的也是 50007，两个断言碰巧都成立，
    # 但 OSError 那条路径一次都没走到。
    monkeypatch.setattr(settings, "EMBEDDING_API_KEY", "test-key")

    def boom(*a, **kw):
        raise OSError("connection reset")

    monkeypatch.setattr(reranker.httpx, "post", boom)
    with pytest.raises(AppException) as exc:
        reranker.rerank("q", ["d"], top_n=1)
    assert exc.value.code == ErrorCode.EMBEDDING_ERROR
    assert "connection reset" not in exc.value.message


def test_reranker_empty_documents_short_circuits(monkeypatch):
    def should_not_be_called(*a, **kw):
        raise AssertionError("不该发请求")

    monkeypatch.setattr(reranker.httpx, "post", should_not_be_called)
    assert reranker.rerank("q", [], top_n=3) == []


def test_reranker_top_n_is_clamped(monkeypatch):
    """top_n 超过候选数时按候选数收敛，别让上游为难。"""
    monkeypatch.setattr(settings, "EMBEDDING_API_KEY", "test-key")
    seen = {}

    class _Resp:
        status_code = 200

        @staticmethod
        def json():
            return {"results": [{"index": 0, "relevance_score": 0.5}]}

    def spy(url, **kw):
        seen["payload"] = kw.get("json")
        return _Resp()

    monkeypatch.setattr(reranker.httpx, "post", spy)
    reranker.rerank("q", ["a", "b"], top_n=99)
    assert seen["payload"]["top_n"] == 2


# ==================== 配置与接口透传 ====================


def test_candidate_k_must_cover_top_k_at_startup():
    import pydantic

    from app.config import Settings

    with pytest.raises(pydantic.ValidationError):
        Settings(RAG_TOP_K=10, RAG_CANDIDATE_K=5, RAG_RERANK_ENABLED=True)
    # 关掉重排时不做这个约束（纯向量检索没有"多召回"的概念）
    assert Settings(RAG_TOP_K=10, RAG_CANDIDATE_K=5, RAG_RERANK_ENABLED=False).RAG_TOP_K == 10


def test_chat_response_carries_reranked_flag(client, make_user, monkeypatch):
    """/api/chat 会显式要求重排，并在响应里回报到底排没排。"""
    from app.services import rag_service

    monkeypatch.setattr(
        rag_service.vector_service, "search",
        lambda db, user, query, kb_ids=None, top_k=5, rerank=False: {
            "query": query, "top_k": top_k, "searched_kb_ids": [1],
            "results": [_hit(1, 0.9)], "reranked": True, "candidate_k": 20,
        },
    )
    monkeypatch.setattr(
        rag_service.llm, "chat",
        lambda system, user, history=None: {"answer": "答案 [1]", "usage": {"total_tokens": 12},
                                            "finish_reason": "stop"},
    )

    admin = make_user("admin")
    r = client.post("/api/chat", json={"query": "q"}, headers=admin["headers"])
    assert r.json()["code"] == 0, r.json()
    assert r.json()["data"]["reranked"] is True


# ==================== 可观测性：孤儿与「没重排的原因」 ====================


def test_skipped_orphans_is_passed_through(env):
    """search() 要把 `_hydrate` 报上来的孤儿数**原样透出**，不能吞掉。

    ⚠️ 注意本用例里 `_hydrate` 是被替掉的，所以它验证的是"透传"这一环；
    "真的会数出孤儿"由 tests/test_vectors.py::test_search_skips_orphan_vectors
    用真实的 `_hydrate` 覆盖（跑变异验证时确认过这个分工）。

    为什么这个数字重要：孤儿会白占 top_k 名额、让结果莫名其妙变少。
    实测为排查它花过不少时间（把 limit、索引、一致性、加载状态全查了一遍）。
    """
    env["results"] = [_hit(1, 0.9), _hit(2, 0.5)]
    env["skipped_orphans"] = 3

    out = vector_service.search(None, _USER, "q", top_k=2)

    assert out["skipped_orphans"] == 3
    assert len(out["results"]) == 2


def test_skip_reason_disabled(env, monkeypatch):
    monkeypatch.setattr(settings, "RAG_RERANK_ENABLED", False)
    env["results"] = [_hit(1, 0.9), _hit(2, 0.5)]

    out = vector_service.search(None, _USER, "q", top_k=2, rerank=True)

    assert out["reranked"] is False
    assert out["rerank_skipped_reason"] == "disabled"


def test_skip_reason_single_candidate(env):
    env["results"] = [_hit(1, 0.9)]

    out = vector_service.search(None, _USER, "q", top_k=5, rerank=True)

    assert out["reranked"] is False
    assert out["rerank_skipped_reason"] == "single_candidate"


def test_skip_reason_failed(env):
    env["results"] = [_hit(1, 0.9), _hit(2, 0.5)]
    env["error"] = AppException(ErrorCode.EMBEDDING_ERROR, "重排服务调用失败，请稍后重试")

    out = vector_service.search(None, _USER, "q", top_k=2, rerank=True)

    assert out["reranked"] is False
    assert out["rerank_skipped_reason"] == "failed"


def test_skip_reason_no_scope(env, monkeypatch):
    monkeypatch.setattr(vector_service, "_resolve_search_scope", lambda db, user, kb_ids: [])

    out = vector_service.search(None, _USER, "q", top_k=2, rerank=True)

    assert out["rerank_skipped_reason"] == "no_scope"


def test_success_has_no_skip_reason(env):
    env["results"] = [_hit(1, 0.9), _hit(2, 0.5)]
    env["order"] = [(1, 0.9), (0, 0.1)]

    out = vector_service.search(None, _USER, "q", top_k=2, rerank=True)

    assert out["reranked"] is True
    assert out["rerank_skipped_reason"] is None


# ==================== 端到端：编号必须跟着重排走 ====================


def test_prompt_numbering_follows_reranked_order(client, make_user, monkeypatch):
    """🔴 重排换了顺序之后，Prompt 里的 [1] 必须是**重排后的第一条**。

    覆盖 search → _hydrate → build_context → 编号这一整条链。
    这条一旦错位，答案里所有引用编号都会指错文档 ——
    属于"测试全绿、答案却错了、而且没人发现"的那类问题，
    所以值得有一条端到端断言把它钉住。
    """
    from app.services import rag_service, vector_service

    monkeypatch.setattr(vector_service, "_resolve_search_scope", lambda db, user, kb_ids: [1])
    monkeypatch.setattr(
        vector_service.embedding, "embed_query", lambda q: [0.0] * settings.EMBEDDING_DIM
    )
    monkeypatch.setattr(vector_service.vector_store, "search", lambda vec, scope, k: [])
    # 关键词路同样替成空路（本用例只关心"编号跟不跟重排走"，见 env fixture 的说明）
    monkeypatch.setattr(vector_service, "_keyword_recall", lambda db, query, scope, limit: [])
    # 向量顺序：A / B / C
    monkeypatch.setattr(
        vector_service, "_hydrate",
        lambda db, hits: ([_hit(1, 0.9, name="A.txt"), _hit(2, 0.8, name="B.txt"),
                           _hit(3, 0.7, name="C.txt")], 0, 0),
    )
    # 重排把 C（原第三条）顶到第一
    monkeypatch.setattr(
        vector_service.reranker, "rerank",
        lambda q, docs, top_n: [(2, 0.95), (0, 0.40), (1, 0.10)],
    )

    captured: dict = {}

    def fake_chat(system, user, history=None):
        captured["user"] = user
        return {"answer": "答 [1]", "usage": {"total_tokens": 9}, "finish_reason": "stop"}

    monkeypatch.setattr(rag_service.llm, "chat", fake_chat)

    admin = make_user("admin")
    body = client.post("/api/chat", json={"query": "问", "top_k": 3},
                       headers=admin["headers"]).json()
    assert body["code"] == 0, body
    assert body["data"]["reranked"] is True

    msg = captured["user"]
    first_block = msg.split("[2]")[0]           # 提示词里的第 1 条资料
    assert "C.txt" in first_block, first_block
    assert "候选正文 3" in first_block, first_block
    assert "A.txt" not in first_block, "编号没跟着重排走"

    # sources 的编号也要对上
    assert [s["index"] for s in body["data"]["sources"]] == [1, 2, 3]
    assert body["data"]["sources"][0]["chunk_id"] == 3
    assert body["data"]["sources"][0]["document_name"] == "C.txt"


# ==================== 代理环境：NO_PROXY 里带方括号的 IPv6 ====================
#
# 故障形状：`NO_PROXY` 里出现 `[::1]`（带方括号的 IPv6 literal）时，
# `httpx.Client()` **在构造那一刻就抛** `InvalidURL: Invalid port: ':1]'` ——
# 一个字节都还没出网。reranker 是仓库里唯一用原生 httpx 的地方，于是整条重排路
# 在这类环境下恒失败（用户看到 50007「重排服务调用失败」，看不出是环境）。
#
# 为什么上面 24 条用例一条都没抓到：它们把 `httpx.post` 整个替掉了，
# 真客户端从来没被构造过。所以这一节**只替 `HTTPTransport.handle_request`**
# （真正出网的那一步），Client 与 HTTPTransport 的构造全程走真代码。
#
# 这不是"迁就某台机器的一次性环境"：带方括号的 IPv6 是 curl / NO_PROXY 的合法写法，
# 而 httpx 0.28.1 的 `get_environment_proxies()` 只认**不带括号**的形式
# （它自己会给 IPv6 补回括号）。Docker Desktop 一类工具注入的正是带括号那种。

_HOSTILE_NO_PROXY = "localhost,.localhost,127.0.0.1,127.0.0.0/8,[::1],::1"
# 干净但**不整齐**：带空白、带重复项、带 CIDR 与 leading-dot 域名。
# 刻意不选一个"规范化前后碰巧相同"的值 —— 那样"没什么可修就别重写"那条守卫
# 会因为 fixture 太干净而恒绿（去空白/去重/丢项都测不出来）。
_CLEAN_NO_PROXY = "localhost, 127.0.0.1,127.0.0.0/8,.corp.example.com,::1,localhost"


def _stub_the_wire(monkeypatch, box: dict) -> None:
    """只替出网那一步；返回结构与上游一致（results[].index / relevance_score）。"""

    def handle(self, request):
        box["url"] = str(request.url)
        return httpx.Response(
            200, json={"results": [{"index": 0, "relevance_score": 0.9}]}
        )

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    monkeypatch.setattr(settings, "EMBEDDING_API_KEY", "test-key")
    # base URL 由模块级 fixture `_default_rerank_endpoint` 钉死；这里不再重复设置，
    # 但要记住它为什么存在 —— 少那一行，本节的用例就会去读机器上的 .env。
    # 代理变量只留 NO_PROXY：有没有 HTTP(S)_PROXY 会决定挂载哪张传输表，
    # 让它随机器漂会让这两条用例时红时绿。
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(var, raising=False)


def test_rerank_reaches_the_wire_under_a_bracketed_ipv6_no_proxy(monkeypatch):
    """🔴 带 `[::1]` 的 NO_PROXY 下，重排必须真能把请求发出去。

    会红的生产改动：去掉规范化（或把 IPv6 去括号那步删掉）—— Client 构造抛
    InvalidURL，被 `except Exception` 包成 50007，本用例拿不到 [(0, 0.9)]。
    """
    monkeypatch.setenv("NO_PROXY", _HOSTILE_NO_PROXY)
    reranker._normalize_proxy_env()      # 进程启动时由模块导入触发，这里显式复现那一刻
    box: dict = {}
    _stub_the_wire(monkeypatch, box)

    assert reranker.rerank("年假几天", ["候选一"], top_n=1) == [(0, 0.9)]
    assert box["url"].endswith("/rerank"), box   # 替身真被走到，而不是短路返回


def test_rerank_reaches_the_wire_under_a_clean_no_proxy(monkeypatch):
    """上一条的**正对照**：同一套替身在干净环境下本来就该绿。

    没有它，上一条红了也说不清是"环境真的有病"还是"替身层级搭错了"。
    """
    monkeypatch.setenv("NO_PROXY", _CLEAN_NO_PROXY)
    box: dict = {}
    _stub_the_wire(monkeypatch, box)

    assert reranker.rerank("年假几天", ["候选一"], top_n=1) == [(0, 0.9)]
    assert box["url"].endswith("/rerank"), box


def test_importing_the_reranker_fixes_the_env_without_being_asked(monkeypatch):
    """规范化必须发生在**导入时**，不能指望调用方记得先调一次。

    会红的生产改动：只定义函数、不在模块级调用它。
    断言落在"真能构造出客户端"上，而不是只比字符串 —— 后者证明不了病治好了。
    """
    monkeypatch.setenv("NO_PROXY", _HOSTILE_NO_PROXY)
    importlib.reload(reranker)
    assert os.environ["NO_PROXY"] == (
        "localhost,.localhost,127.0.0.1,127.0.0.0/8,::1,::1"
    )
    httpx.Client()      # 不抛即通过：这才是"修好了"的可观测证据


@pytest.mark.parametrize(
    "raw,expected",
    [
        # 唯一该动的一类：整项就是一个带方括号的 IPv6 literal
        ("[::1]", "::1"),
        ("[2001:DB8::1]", "2001:DB8::1"),
        ("localhost,[::1],::1", "localhost,::1,::1"),
        # 其余一律原样：这些项 httpx 本来就解析得动，改它们只会改语义
        ("localhost,127.0.0.1,127.0.0.0/8", "localhost,127.0.0.1,127.0.0.0/8"),
        ("*.corp.example.com", "*.corp.example.com"),
        ("*", "*"),
        ("", ""),
        # 带端口的 IPv6：httpx 的 no_proxy 解析根本不支持端口，去括号会把
        # `[::1]:8080` 变成 `::1:8080`（另一个合法 IPv6！）—— 静默改语义，不许动
        ("[::1]:8080", "[::1]:8080"),
        # 不是 IPv6 的方括号内容：不许当成 IPv6 去括号
        ("[localhost]", "[localhost]"),
    ],
)
def test_unbracketing_touches_only_whole_ipv6_literals(raw, expected):
    assert reranker._unbracket_ipv6_no_proxy(raw) == expected


def test_a_clean_env_is_left_byte_identical(monkeypatch):
    """没什么可修的时候不许顺手重写 env。

    会红的生产改动：把规范化写成"总是重写一遍"（去空白 / 去重 / 只保留认识的项）——
    动别人的代理配置就是动别人的网络路径，宁可一个字节都不改。
    """
    monkeypatch.setenv("NO_PROXY", _CLEAN_NO_PROXY)
    before = dict(os.environ)
    reranker._normalize_proxy_env()
    assert dict(os.environ) == before


# ==================== 脏数据不许击穿降级 ====================
# 会红的生产改动：把 int(index)/float(score) 留在 try 之外 —— 上游返回非数值时
# ValueError 穿透 vector_service 只 catch AppException 的降级层，整个问答变 500，
# 与"重排失败必须降级"的承诺直接矛盾。修法沿用本文件既有口径：脏项跳过、全脏返空。


def _dirty_resp(results):
    class _Resp:
        status_code = 200

        @staticmethod
        def json():
            return {"results": results}

    return _Resp()


def test_reranker_skips_non_numeric_index(monkeypatch):
    monkeypatch.setattr(settings, "EMBEDDING_API_KEY", "test-key")
    monkeypatch.setattr(reranker.httpx, "post", lambda *a, **kw: _dirty_resp(
        [{"index": "abc", "relevance_score": 0.9}, {"index": 0, "relevance_score": 0.8}]))
    assert reranker.rerank("q", ["d0", "d1"], top_n=2) == [(0, 0.8)]


def test_reranker_skips_non_numeric_score(monkeypatch):
    monkeypatch.setattr(settings, "EMBEDDING_API_KEY", "test-key")
    monkeypatch.setattr(reranker.httpx, "post", lambda *a, **kw: _dirty_resp(
        [{"index": 0, "relevance_score": "high"}, {"index": 1, "relevance_score": 0.5}]))
    assert reranker.rerank("q", ["d0", "d1"], top_n=2) == [(1, 0.5)]


def test_reranker_skips_non_finite_score(monkeypatch):
    """NaN/inf 解析得动但进 SSE meta 就是非法 JSON —— 同样算脏项。"""
    monkeypatch.setattr(settings, "EMBEDDING_API_KEY", "test-key")
    monkeypatch.setattr(reranker.httpx, "post", lambda *a, **kw: _dirty_resp(
        [{"index": 0, "relevance_score": float("nan")},
         {"index": 1, "relevance_score": float("inf")},
         {"index": 2, "relevance_score": 0.4}]))
    assert reranker.rerank("q", ["d0", "d1", "d2"], top_n=3) == [(2, 0.4)]


def test_reranker_skips_fractional_index(monkeypatch):
    """1.5 会被 int() 静默截成 1 —— 分数按到别的文档上，和越界同罪。"""
    monkeypatch.setattr(settings, "EMBEDDING_API_KEY", "test-key")
    monkeypatch.setattr(reranker.httpx, "post", lambda *a, **kw: _dirty_resp(
        [{"index": 1.5, "relevance_score": 0.9}, {"index": 0, "relevance_score": 0.8}]))
    assert reranker.rerank("q", ["d0", "d1"], top_n=2) == [(0, 0.8)]


def test_reranker_all_dirty_returns_empty(monkeypatch):
    """全脏返空 → search 的"未返回结果也降级"接住，问答不失败。"""
    monkeypatch.setattr(settings, "EMBEDDING_API_KEY", "test-key")
    monkeypatch.setattr(reranker.httpx, "post", lambda *a, **kw: _dirty_resp(
        [{"index": "x", "relevance_score": "y"}]))
    assert reranker.rerank("q", ["d0"], top_n=1) == []
