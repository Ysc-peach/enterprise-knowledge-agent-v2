"""Tier 1b（真向量路）的测试。

需要真 Milvus / 真 embedding 的部分**不在这里跑** —— 这里测的是四件
"不接网络也必须成立"的事，它们恰好是跑真库时最容易出事的地方：

  1. **隔离**：评测的 chunk_id 从评测库自己发，和生产集合里的真实 id 撞车 ——
     撞了就是"评测覆盖掉生产向量"。
  2. **跳过语义**：没有 key / Milvus 不在时必须是 `skipped` + 指标 None，
     不能返回 0（spec 错误处理矩阵第一条）。
  3. **口径自报**：结果里的 `engine` 块必须说清"这一轮量的是哪条关键词路"，
     而且那句话要由连接实测的方言决定 —— 不然报告会把"混合检索 recall"写过头。
  4. **残留向量**：写之前必须把评测集合**整个清空**。只按当前 kb 删在内存 SQLite
     上恰好等价于清空（每轮自增都从 1 开始），在真 MySQL 上就不是（自增会涨），
     于是旧向量变成占 top_k 名额的孤儿 —— 2026-10-19 第一次 `--mysql` 跑评测抓到的。

⚠️ 真连 Milvus 的那一条在 `tests/test_vectors_integration.py`，不放这里。
理由是 `conftest._guard_real_milvus` 这个 autouse 防护把本文件的
`upsert / flush / clear_collection / embed_texts` 全换成了哑元（防的是 2026-10-14
"跑一次全量测试删掉真库向量"那起事故）—— 在这里写"真库行为"的用例，测的其实是哑元，
而且会稳定红成"写完查回来 0 条"那种看不出原因的假警报。
"""

import pytest
from sqlalchemy import select

from app.config import settings
from app.models import DocumentChunk, KnowledgeBase
from app.rag import vector_store
from evaluation import dataset, harness



@pytest.fixture
def seeded():
    """建库 + 灌语料（纯 SQLite，不碰 Milvus、不花钱）。"""
    factory = harness.build_session_factory()
    harness.ingest(factory, dataset.suite("policy"))
    return factory


# 🔴 `embed_corpus` 的桩**必须记录第二个实参**。
# Task 3 评审指出：以前每条用例都写成 `lambda factory, collection: 42`，把实参丢掉，
# 于是"写路径用的集合名"在这个文件里**没有任何观察者** —— `run_tier1b` 一旦给写入
# 和读取传两个不同的名字（写入套了 `s.milvus_collection`、读取忘了套，或反过来），
# 数字会变成"向量臂全 0"，而这里的用例照样全绿，因为读路径的桩只看得到读路径。
# 套件化之前这条不可能出错（两边共用一个 `EVAL_COLLECTION` 常量），贯穿套件之后
# 它就变成可能 —— 所以观察者要跟着补上。用 `_embed_stub(...)` 而不是散落的 lambda。
def _embed_stub(seen: list, written: int = 42):
    """记录每次 `embed_corpus` 收到的集合名，返回一个非零写入条数。"""

    def _stub(factory, collection):
        seen.append(collection)
        return written

    return _stub


# ==================== 1. 隔离 ====================


def test_eval_collection_name_is_not_the_production_one():
    """评测集合必须与生产集合**不同名**。

    同名会怎样：评测的 chunk_id 从 1 开始，生产库里 id=1 的向量属于某份真实文档 ——
    upsert 按主键覆盖，于是"跑一次评测"= 悄悄改掉生产数据。
    """
    coll = dataset.suite("policy").milvus_collection
    assert coll != settings.MILVUS_COLLECTION
    assert "eval" in coll


def test_embed_corpus_writes_into_the_eval_collection_only(seeded, monkeypatch):
    """灌向量时 vector_store **实际看到**的集合名必须来自参数，且一个块一条、id 与库内一致。

    这条断的是调用记录：`seen["collection"]` 是 `ensure_collection` 被真调用那一刻
    读到的 `settings.MILVUS_COLLECTION`。上一版这里先把 settings 设成评测名再来断言
    评测名，等于把要证的结论写进前提 —— `_eval_collection` 那层 patch 变异掉也不会红。
    现在外层钉死生产名：seen 里出现评测名，只能是参数经 patch 流进来了。
    """
    eval_collection = dataset.suite("policy").milvus_collection
    seen: dict = {"collection": None, "cleared": [], "rows": []}

    def fake_ensure():
        seen["collection"] = settings.MILVUS_COLLECTION

    with monkeypatch.context() as m:
        m.setattr(settings, "MILVUS_COLLECTION", "document_chunks")
        m.setattr(harness.vector_store, "ensure_collection", fake_ensure)
        m.setattr(harness.vector_store, "clear_collection",
                  lambda name: seen["cleared"].append(name) or 0)
        m.setattr(harness.vector_store, "flush", lambda: True)
        m.setattr(harness.embedding, "embed_texts",
                  lambda texts: [[0.1] * settings.EMBEDDING_DIM for _ in texts])
        m.setattr(harness.vector_store, "upsert", lambda rows: seen["rows"].extend(rows) or len(rows))
        written = harness.embed_corpus(seeded, eval_collection)

    assert seen["collection"] == eval_collection, "写进了生产集合"
    assert seen["cleared"] == [eval_collection], "清错了集合"
    assert written == len(seen["rows"]) > 0

    with seeded() as db:
        chunks = list(db.scalars(select(DocumentChunk)))
    assert {r.chunk_id for r in seen["rows"]} == {c.id for c in chunks}, (
        "向量主键与库内 chunk 不一致 —— 检索命中后回库取正文会取错或取不到"
    )


def test_embed_rows_carry_the_right_kb_doc_and_page(seeded, monkeypatch):
    """kb_id / document_id / page_number 必须原样带上：权限过滤与引用展示都靠它们。

    页码这一项在本语料里**全是 None**（都是 .md，没有页的概念），所以这里断言的是
    "None 被原样带过去、没被换成 0" —— 用 0 当哨兵会和"第 0 页"混淆，
    这条在 `vector_store.upsert` 的注释里也写过。
    """
    rows: list = []
    with seeded() as db:
        kb_id = db.scalar(select(KnowledgeBase.id))
        chunk_doc = dict(db.execute(
            select(DocumentChunk.id, DocumentChunk.document_id)
        ).all())
        assert chunk_doc, "语料没切出块来"

    def capture(to_write):
        rows.extend(to_write)
        return len(to_write)

    with monkeypatch.context() as m:
        # 这里不再替 settings.MILVUS_COLLECTION 设值：本用例断的是行的字段内容，
        # vector_store 全部是哑元、不读配置；把配置设成评测名反而会把
        # "名字从哪来"的口径搅浑（见上面那条用例的 docstring）。
        m.setattr(harness.vector_store, "ensure_collection", lambda: None)
        m.setattr(harness.vector_store, "clear_collection", lambda name: 0)
        m.setattr(harness.vector_store, "flush", lambda: True)
        m.setattr(harness.embedding, "embed_texts",
                  lambda texts: [[0.1] * settings.EMBEDDING_DIM for _ in texts])
        m.setattr(harness.vector_store, "upsert", capture)
        harness.embed_corpus(seeded, dataset.suite("policy").milvus_collection)

    assert rows, "一条都没写"
    assert {r.knowledge_base_id for r in rows} == {kb_id}, "评测语料只该有一个库"
    assert {r.document_id for r in rows} == set(chunk_doc.values())
    assert all(r.page_number is None for r in rows), "全 .md 语料不该冒出页码"


# ==================== 2. 跳过语义 ====================


def test_run_tier1b_skips_without_an_embedding_key(monkeypatch):
    """没 key → skipped + 指标 None。给 0 会让"没测"看起来像"检索很差"。"""
    monkeypatch.setattr(settings, "EMBEDDING_API_KEY", "")
    out = harness.run_tier1b(dataset.suite("policy"))
    assert out["skipped"], out
    assert out["recall_at_k"] is None and out["mrr"] is None
    # skipped 形状也要带套件名：跨套件表要在"这一档没跑"的情况下仍然说得出是哪一套
    assert out["suite"] == "policy"


def test_run_tier1b_skips_when_milvus_is_unreachable(monkeypatch):
    """Milvus 不在 → 同样是 skipped，而不是抛异常把整个报告带崩。"""
    from app.core.exceptions import AppException
    from app.core.response import ErrorCode

    def boom():
        raise AppException(ErrorCode.MILVUS_ERROR, "向量服务暂时不可用，请稍后重试")

    monkeypatch.setattr(settings, "EMBEDDING_API_KEY", "test-key")
    # 两个入口都换成 boom：`embed_corpus` 现在第一步就 `get_client()` 清集合，
    # 只替 `ensure_collection` 的话，真 Milvus 在跑时这一步会先成功（把真集合删了），
    # 用例就不是在测"Milvus 不可达"了。
    monkeypatch.setattr(harness.vector_store, "get_client", boom)
    monkeypatch.setattr(harness.vector_store, "ensure_collection", boom)
    out = harness.run_tier1b(dataset.suite("policy"))
    assert out["skipped"], out
    assert "Milvus" in out["skipped"] or "向量" in out["skipped"]


def test_run_tier1b_skips_when_the_upstream_fails_mid_measurement(monkeypatch):
    """🔴 上游在**写完向量之后**失败，也必须是 skipped，而不是把异常抛穿整份报告。

    2026-10-27 实测：这台机器 key 在、Milvus 通，于是 `python -m evaluation.report`
    （本该是免费、离线、不花钱的那一档门禁）真的去跑了 Tier 1b；跑到一半 embedding
    读超时，异常从测量循环里直接抛穿 —— Tier 1a 的数字、报告文件、门禁退出码
    全被它一起带走，而进程在这之前已经白挂了二十分钟。

    两件事各自成立才叫门禁：跑不跑由**意图**决定（见 report 的用例），
    跑砸了由**本档**承担 —— 一个外部依赖抖动不该让另一档的结论也变成没有结论。
    """
    from app.core.exceptions import AppException
    from app.core.response import ErrorCode

    def _timeout(*args, **kwargs):
        raise AppException(ErrorCode.EMBEDDING_ERROR, "向量服务请求超时，请稍后重试")

    monkeypatch.setattr(settings, "EMBEDDING_API_KEY", "test-key")
    # 写入这一步假装成功：本用例要测的是"测量中途"炸，不是准备阶段炸
    # （准备阶段炸的那条上面已经守着）。
    monkeypatch.setattr(harness, "embed_corpus", _embed_stub([], 24))
    monkeypatch.setattr(harness, "_retrieve_real", _timeout)

    out = harness.run_tier1b(dataset.suite("policy"), backend=harness.EVAL_SQLITE)
    assert out["skipped"], out
    assert "超时" in out["skipped"] or "失败" in out["skipped"], out["skipped"]
    assert out["recall_at_k"] is None and out["arms"] == {}, out


def test_retrieval_also_runs_against_the_eval_collection(monkeypatch):
    """🔴 隔离必须覆盖**读路径**，而且读与写必须是**同一个**集合名。

    这条是被真库跑出来的 bug 逼出来的：`embed_corpus` 套在 `_eval_collection(集合名)` 里写，
    但 `run_tier1b` 取结果时忘了套同一层 —— 于是四臂查的是生产集合（空的），
    `vector` 臂 recall 全 0，而 hybrid 臂靠关键词路拿到 1.0，
    看起来像"向量路没用"，实际是查错了库。单元测试抓不到，因为它把 search 整个替掉了。

    现在再加一层：桩把**写入**收到的集合名也记下来，断"写=读"。
    套件化之前两侧共用同一个常量，结构上不可能不一致；现在两侧各有一次
    `s.milvus_collection` 取值，写错一侧（比如把 `settings.MILVUS_COLLECTION` 塞进读路径）
    只会让向量臂变成 0，而原有断言照样绿 —— 补上这个观察者才有牙齿。
    """
    read_names: list = []
    write_names: list = []

    def fake_search(db, user, query, kb_ids=None, top_k=None, rerank=False):
        read_names.append(settings.MILVUS_COLLECTION)
        return {"results": [], "searched_kb_ids": [1], "reranked": False,
                "skipped_orphans": 0, "dropped_non_current": 0}

    with monkeypatch.context() as m:
        m.setattr(settings, "EMBEDDING_API_KEY", "test-key")
        m.setattr(harness, "embed_corpus", _embed_stub(write_names))
        m.setattr(harness.vector_service, "search", fake_search)
        out = harness.run_tier1b(dataset.suite("policy"))

    assert out["skipped"] is None
    assert read_names, "一次检索都没发生"
    expected = dataset.suite("policy").milvus_collection
    assert set(read_names) == {expected}, f"有臂查了别的集合：{sorted(set(read_names))}"
    assert write_names == [expected], f"写进了别的集合：{write_names}"
    # 这一句才是"写路径有观察者"的全部内容：两侧名字必须来自同一个套件字段。
    assert set(write_names) == set(read_names), "写入与读取用了不同的集合名"


def test_run_tier1b_threads_the_suite_it_was_given(tmp_path, monkeypatch):
    """🔴 贯穿守卫：换一套语料，集合名、语料、时效判定都要跟着换。

    为什么用现场合成的第二套件而不是 policy：本文件的其余用例全都吃 policy，
    它们绿着只能证明"policy 这一条路是通的"。而 Task 9 之后真正会出错的是
    "新套件注册了，但某一路还是从 registry/config 里拿到的旧名字" —— 那种错
    只有换一个套件才看得见。名字与 policy 完全不同，所以任何回落都会红。
    """
    corpus = tmp_path / "mfg_like"
    corpus.mkdir()
    (corpus / "process-card.md").write_text("注塑工艺卡：模温 80±5 ℃。\n", encoding="utf-8")
    cases = tmp_path / "cases_mfg_like.jsonl"
    cases.write_text(
        '{"id": "mfg-001", "category": "policy_fact", "question": "模温多少", '
        '"expect": [{"doc": "process-card", "quote": "模温 80±5 ℃"}]}\n',
        encoding="utf-8",
    )
    second = dataset.Suite(
        name="mfg_like", corpus_dir=corpus, cases_file=cases,
        milvus_collection="document_chunks_eval_mfg_like",
        superseded_by={}, retired={}, required_categories=frozenset(),
    )
    assert second.milvus_collection != dataset.suite("policy").milvus_collection

    read_names: list = []
    write_names: list = []

    def fake_search(db, user, query, kb_ids=None, top_k=None, rerank=False):
        read_names.append(settings.MILVUS_COLLECTION)
        return {"results": [], "searched_kb_ids": [1], "reranked": False,
                "skipped_orphans": 0, "dropped_non_current": 0}

    with monkeypatch.context() as m:
        m.setattr(settings, "EMBEDDING_API_KEY", "test-key")
        m.setattr(harness, "embed_corpus", _embed_stub(write_names))
        m.setattr(harness.vector_service, "search", fake_search)
        out = harness.run_tier1b(second, k=5, backend=harness.EVAL_SQLITE)

    assert out["suite"] == "mfg_like", "结果没自报套件 —— 数字脱离了语料就没有口径"
    assert write_names == [second.milvus_collection], write_names
    assert set(read_names) == {second.milvus_collection}, read_names
    assert out["engine"]["collection"] == second.milvus_collection
    # 用例数来自第二套件那一条用例：还在吃 policy 的话这里会是 76
    assert out["samples"]["graded"] == 1, out["samples"]


def test_recall_by_k_is_monotonic_and_reported(monkeypatch):
    """`recall@1 ≤ recall@3 ≤ recall@5` —— 这条不变量抓的是"名次深度算错了"。

    结果已按名次排序，放宽 k 只会多容纳候选，不可能让命中变少。
    真出现倒挂，说明 `evaluate` 或这里的截断写反了（比如按分数重排了一次）。
    """
    def fake_search(db, user, query, kb_ids=None, top_k=None, rerank=False):
        # 造一个"正确答案排在第 2 名"的检索结果：recall@1 必须低于 recall@3
        return {
            "results": [
                {"content": "无关内容", "document_name": "噪声.md", "chunk_id": 1},
                {"content": "住宿标准：经理级 800 元/晚", "document_name": "差旅.md", "chunk_id": 2},
            ],
            "searched_kb_ids": [1], "reranked": False,
            "skipped_orphans": 0, "dropped_non_current": 0,
        }

    with monkeypatch.context() as m:
        m.setattr(settings, "EMBEDDING_API_KEY", "test-key")
        m.setattr(harness, "embed_corpus", _embed_stub([]))
        m.setattr(harness.vector_service, "search", fake_search)
        out = harness.run_tier1b(dataset.suite("policy"), k=5)

    for name, arm in out["arms"].items():
        by_k = arm["recall_by_k"]
        assert {"1", "3", "5"} <= set(by_k), f"{name} 少了名次深度：{by_k}"
        assert by_k["1"] <= by_k["3"] <= by_k["5"], f"{name} 的名次深度倒挂：{by_k}"
    assert out["arms"]["vector"]["recall_by_k"]["1"] == 0.0, (
        "正确块全在第 2 名时 recall@1 就该是 0 —— 不是 0 说明 k 没起作用"
    )
    # 替身对每条用例都返回同样两块，所以只有 exp-001 的 quote 能命中：
    # 放宽名次深度把它从 0 捞回来（0.0 → 1/38），这才是 k 生效的证据。
    assert out["arms"]["vector"]["recall_by_k"]["3"] > out["arms"]["vector"]["recall_by_k"]["1"]


# ==================== 3. 口径自报 ====================

def test_result_states_which_paths_were_actually_measured(monkeypatch, seeded):
    """结果要自己说清"这次量的是什么"，不能只留一个 recall 数字。

    三个必须出现在返回里的自报字段：走没走真向量、关键词路是哪条分支、
    语料与集合名。缺任何一个，数字都会被读得比实际更大。
    """
    calls: list = []
    written_names: list = []

    def fake_search(db, user, query, kb_ids=None, top_k=None, rerank=False):
        calls.append({"query": query, "rerank": rerank, "hybrid": settings.RAG_HYBRID_ENABLED})
        return {"results": [], "searched_kb_ids": [1], "reranked": False,
                "skipped_orphans": 0, "dropped_non_current": 0}

    with monkeypatch.context() as m:
        m.setattr(settings, "EMBEDDING_API_KEY", "test-key")
        m.setattr(harness, "embed_corpus", _embed_stub(written_names))
        m.setattr(harness.vector_store, "ensure_collection", lambda: None)
        m.setattr(harness.vector_store, "delete_by_kb", lambda kb: 0)
        m.setattr(harness.vector_service, "search", fake_search)
        out = harness.run_tier1b(dataset.suite("policy"))

    assert out["skipped"] is None
    assert out["engine"]["vector_path"] == "real milvus"
    # 口径断言按**内容**而不是逐字相等：这条要抓的是"SQLite 那一轮不许声称走过全文检索"，
    # 逐字钉死标签字符串的话，改一个字就要来改测试，而真正的性质（哪条分支）没被盯住。
    assert out["engine"]["backend"] == "sqlite"
    assert "LIKE" in out["engine"]["keyword_path"]
    assert "FULLTEXT" not in out["engine"]["keyword_path"]
    assert out["engine"]["database"]
    assert out["engine"]["collection"] == dataset.suite("policy").milvus_collection
    # 自报的集合名必须就是**实际写入**用的那一个：报告里那句"量的是哪个集合"
    # 要是自己算的而不是转录的，它就和真实行为各说各话了。
    assert written_names == [out["engine"]["collection"]]
    assert out["suite"] == "policy"
    assert {c["rerank"] for c in calls} == {False, True}, "重排开/关两臂必须都跑"
    # samples 是 {"graded":…, "refusal":…}（判命中的条数 / 该拒答的条数），不是一个数
    assert sum(out["samples"].values()) > 0
    assert set(out["arms"]) == {"vector", "vector+rerank", "hybrid", "hybrid+rerank"}


# ==================== 4. 集合里的残留向量（2026-10-19 真事故） ====================


def test_reset_clears_the_eval_collection_and_never_the_production_one(monkeypatch):
    """清空评测集合时，被清的名字必须**只有参数里那个评测集合**。

    这条挡的是最贵的一种错：写成 `settings.MILVUS_COLLECTION`、或者忘了套
    `_eval_collection` 那层 patch —— 两者都会清掉生产向量。断言拿的是**调用记录**，
    所以参数怎么拼的都跑不掉。名字从注册表取（Task 3 起它是唯一来源），
    并把未打补丁的配置钉在生产值上：记录里出现生产名 = 实现读错了来源。
    """
    calls: list = []
    monkeypatch.setattr(harness.vector_store, "clear_collection",
                        lambda name: calls.append(name) or 0)
    monkeypatch.setattr(harness.vector_store, "ensure_collection", lambda: None)
    monkeypatch.setattr(settings, "MILVUS_COLLECTION", "document_chunks")

    harness.reset_eval_collection(dataset.suite("policy").milvus_collection)

    assert calls == [dataset.suite("policy").milvus_collection], calls
    assert settings.MILVUS_COLLECTION not in calls, calls


def test_reset_clears_the_suite_collection_not_the_configured_one(monkeypatch):
    """🔴 名字必须来自参数，不能来自 settings.MILVUS_COLLECTION。
    断言的是调用记录，不是返回值 —— 返回值一致但打错集合是可能的。"""
    calls = []
    monkeypatch.setattr(
        vector_store, "clear_collection",
        lambda coll: calls.append(coll) or 0,
    )
    monkeypatch.setattr(vector_store, "ensure_collection", lambda: None)
    monkeypatch.setattr(settings, "MILVUS_COLLECTION", "document_chunks")

    harness.reset_eval_collection("document_chunks_eval_mfg")

    assert calls == ["document_chunks_eval_mfg"]
    assert "document_chunks" not in calls, "清掉了生产集合"


def test_clear_collection_has_no_default_collection_name():
    """`clear_collection` 不许给集合名留默认值。

    有默认值 = "清空生产向量"和"清空评测集合"是同一个调用的两种拼写，
    少打一个参数不会报错，只会删错东西。名字必须显式传是这个函数唯一的护栏。

    读的是**源码**而不是 `inspect.signature(函数)`：本文件的
    `clear_collection` 已经被 conftest 的写操作哑元替掉了（参数是 `*args`），
    拿活对象查签名会 KeyError —— 那正是防护在生效的证据，顺手也说明了为什么
    "真库行为"的用例必须放在 `test_vectors_integration.py`。
    """
    import re
    from pathlib import Path

    src = Path(vector_store.__file__).read_text(encoding="utf-8")
    sigs = re.findall(r"^def clear_collection\((.*?)\)", src, flags=re.M)
    assert sigs, "找不到 clear_collection 的定义"
    assert "=" not in sigs[0], f"集合名不该有默认值：{sigs[0]}"


def test_embed_corpus_resets_before_it_writes(monkeypatch, seeded):
    """`embed_corpus` 必须**先清集合再写**。

    为什么 `delete_by_kb(本轮 kb)` 不够：它只在"每一轮的 kb_id 都一样"时才等价于清空，
    而内存 SQLite 恰好每轮都从 1 开始，所以这个前提在 SQLite 后端从来没有被检验过。
    真 MySQL 上自增 id 会跨过删除继续涨 —— 于是本轮删的是 kb 6，集合里留的是 kb 1 的
    24 条向量，它们回库取正文必然取不到，全变成"占 top_k 名额但不给内容"的孤儿。
    """
    order: list = []
    monkeypatch.setattr(harness, "reset_eval_collection",
                        lambda collection: order.append("reset"))
    monkeypatch.setattr(harness.vector_store, "delete_by_kb",
                        lambda kb: order.append("delete_by_kb") or 0)
    monkeypatch.setattr(harness.vector_store, "upsert",
                        lambda rows: order.append("upsert") or len(rows))
    monkeypatch.setattr(harness.vector_store, "flush", lambda: True)
    monkeypatch.setattr(harness.embedding, "embed_texts",
                        lambda texts: [[0.1] * settings.EMBEDDING_DIM for _ in texts])

    harness.embed_corpus(seeded, dataset.suite("policy").milvus_collection)
    assert order[0] == "reset", order
    assert "upsert" in order, order


def test_run_tier1b_still_skips_when_milvus_reset_fails(monkeypatch):
    """清集合这一步失败时，必须走 skipped，而不是抛出去把整个报告带崩。"""
    from app.core.exceptions import AppException
    from app.core.response import ErrorCode

    def boom(collection):
        raise AppException(ErrorCode.MILVUS_ERROR, "向量服务暂时不可用，请稍后重试")

    monkeypatch.setattr(settings, "EMBEDDING_API_KEY", "test-key")
    # 嵌入换成替身：否则失败点落在 embed_texts 上，测的就不是"清集合失败"了
    monkeypatch.setattr(harness.embedding, "embed_texts",
                        lambda texts: [[0.1] * settings.EMBEDDING_DIM for _ in texts])
    monkeypatch.setattr(harness, "reset_eval_collection", boom)
    out = harness.run_tier1b(dataset.suite("policy"))
    assert out["skipped"], out
