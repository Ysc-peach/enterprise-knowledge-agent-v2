"""pytest 公共夹具。

用 SQLite 内存库跑测试，绝不碰你的 MySQL：
通过 dependency_overrides 把 get_db 换成测试 session，
被测代码一行都不用改。

末尾那两个 `sample_*` 工厂是**跨文件共用**的形状夹具（Tasks 5/6/7 的用例都吃它们），
不是本次改动引入的惯例：三份假结果各写各的，"报告读的那个形状"就会有三种版本，
红的时候说不清是实现错了还是夹具错了。
"""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import create_app
from app.core.security import hash_password
from app.db.base import Base
from app.db.init_db import DEFAULT_ROLES
from app.db.session import get_db
from app.models import Role, User

# "sqlite://" = 内存数据库。
# StaticPool + check_same_thread=False 让所有连接共用同一个内存库（否则每个连接看到的是空库）
test_engine = create_engine(
    "sqlite://",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestSessionLocal = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)


@pytest.fixture(scope="session")
def client():
    # 建表（导入 app.models 时 Role / User 已注册到 Base.metadata）
    Base.metadata.create_all(bind=test_engine)
    with TestSessionLocal() as db:
        # ⚠️ **幂等插入**，不能直接 add：`client` 是 session 级的，只在**首次被请求**时
        # 初始化；而 `_fresh_tables`（function 级 autouse）每个用例都会重建角色表。
        # 若某个不请求 client 的用例（如纯限流测试）先跑过，表里已经有角色了，
        # 这里再 add 一次就会撞 `UNIQUE constraint failed: roles.code` —— 而且报在
        # setup 阶段，看上去像"某个用例坏了"，实际是 fixture 顺序问题。
        # （与 `init_db._seed_roles` 同一做法：有就跳过。）
        existing = {
            code for (code,) in db.execute(select(Role.code)).all()
        }
        for item in DEFAULT_ROLES:
            if item["code"] not in existing:
                db.add(Role(**item))
        db.commit()

    app = create_app()

    def override_get_db():
        db = TestSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    # 不用 with，就不会触发 lifespan；建表在真实环境由 main.py 的 init_db() 负责
    return TestClient(app)


@pytest.fixture
def session_factory():
    """直接拿测试 Session 用，验证事务边界这类不经过 HTTP 的行为。"""
    return TestSessionLocal


@pytest.fixture(autouse=True)
def _fresh_tables():
    """⚠️ 每个用例都从**干净的表**开始。

    以前没有这个 fixture，所有用例共享库里的累积数据 —— 于是断言只能写成
    "调用前后的差值"，而差值断言一旦有人中途多写一条，报错就变成
    "应差 2 实差 3"，归因线索全丢。在这里清一次比在每条断言里绕便宜得多。

    默认角色一并重建：`drop_all` 会把 `client` 那个 session 级 fixture 建好的
    角色表内容带走，所以每次重建都要把它放回去（注册/登录都依赖它）。
    """
    Base.metadata.drop_all(bind=test_engine)
    Base.metadata.create_all(bind=test_engine)
    with TestSessionLocal() as db:
        for item in DEFAULT_ROLES:
            db.add(Role(**item))
        db.commit()
    yield


@pytest.fixture(autouse=True)
def _disable_rate_limit(monkeypatch):
    """默认关掉限流。

    绝大多数用例验证的是别的行为，不该被"每分钟 N 次"的配额干扰
    （测试会反复调 /api/chat，很容易撞上限）。
    专测限流的用例自己把开关和配额打开 —— 见 tests/test_limiter.py。
    """
    from app.config import settings

    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    yield


@pytest.fixture(autouse=True)
def _guard_real_milvus(monkeypatch, request):
    """🔴 测试绝不能碰真 Milvus 的**写/删** —— 一律换成哑元。

    背景（2026-10-14 事故，已实测复现）：
    `test_documents.py` / `test_knowledge.py` / `test_regressions.py` 里有若干用例
    调"删文档 / 删知识库"接口，而后端的清向量函数（`_purge_vectors`）**真连 Milvus**；
    测试库（SQLite）的 id 从 1 开始，**与真库 id 撞车** ——
    结果：每跑一次全量测试，真库 `doc_id=1` / `kb_id=1` 的向量就被真删一次。
    "数据又丢了"就是这么来的（当天跑三次全量 → 删三次，而后只能重新向量化）。

    防护语义：`upsert` / `delete_by_document` / `delete_by_kb` / `clear_collection` /
    `flush` / `ensure_loaded` 走哑元（不执行真操作、返回无害值）。**只读函数（search /
    count / list_*）不拦** ——
    它们不产生破坏，拦了反而让"检索路径"的用例失去意义。

    放行条件：`tests/test_vectors_integration.py`（唯一真连 Milvus 的集成测试，
    用 9 亿高位隔离 id、跑完即删）—— 真连是它存在的意义，mock 了就没意义了。
    注意放行**按文件**而不是按环境变量：否则"设了 RUN_MILVUS_INTEGRATION=1 跑全量"
    会让所有测试一起失去防护。

    防退用例：`tests/test_regressions.py::test_milvus_destructive_calls_are_guarded`
    （断言哑元标记还在 —— 谁删掉这段防护，它会立刻红）。
    """
    node_path = getattr(request.node, "path", None) or request.node.fspath
    if str(node_path).endswith("test_vectors_integration.py"):
        # 集成测试真连；它自己用高位隔离 id，不会碰真实数据
        yield
        return

    from app.config import settings as settings_mod
    from app.rag import vector_store

    def _guard(name: str, ret):
        def fake(*args, **kwargs):
            return ret

        # 标记：防退用例靠它识别"此刻挂着的是哑元而不是真实现"
        fake._is_milvus_guard = True
        fake._guard_name = name
        return fake

    def _fake_upsert(rows):
        # 真实现返回"成功写入的条数"，哑元保持同构，调用方的日志/断言不会失真
        return len(rows)

    _fake_upsert._is_milvus_guard = True
    _fake_upsert._guard_name = "upsert"

    monkeypatch.setattr(vector_store, "upsert", _fake_upsert)
    # 删返回 0（= "没删任何东西"）是最诚实的中性值：
    # 调用方只在 removed 非零时打日志，返回 0 不会伪造"已清理"的记录
    monkeypatch.setattr(vector_store, "delete_by_document", _guard("delete_by_document", 0))
    monkeypatch.setattr(vector_store, "delete_by_kb", _guard("delete_by_kb", 0))
    # `clear_collection` 是"按主键清空整个集合"，破坏半径比 delete_by_kb 更大一档，
    # 而且它是**产品函数**（评测与运维重建走它）—— 测试里没有理由真执行它。
    monkeypatch.setattr(vector_store, "clear_collection", _guard("clear_collection", 0))
    # flush / load 同样是**对共享实例改状态**的操作（2026-10-14 新加的这两条）。
    # 不拦的话：每跑一次向量化用例，就真去 flush / load 一次真库的 collection。
    monkeypatch.setattr(vector_store, "flush", _guard("flush", True))
    monkeypatch.setattr(vector_store, "ensure_loaded", _guard("ensure_loaded", True))
    # 单元测试默认采用 inline 模式且不自动向量化，避免与测试"显式向量化顺序"的用例冲突；
    # 自动向量化与 Redis Worker 模式由专门的 V2.0 测试显式开启并验证。
    monkeypatch.setattr(settings_mod, "WORKER_MODE", "inline")
    monkeypatch.setattr(settings_mod, "AUTO_VECTORIZE_ON_INGEST", False)
    # 既有 test_agent_stream.py 仅替掉 llm.chat 而未替掉 llm.stream_chat；默认关掉逐字流式，
    # 由 V2.1 专项测试显式开启验证 Agent 逐字 SSE 流式输出。
    monkeypatch.setattr(settings_mod, "AGENT_STREAM_TOKENS", False)

    # ---- Embedding（硅基流动 API）：同一条理由的延伸 —— 测试绝不打花真钱的路径 ----
    # 防的是"漏挂 mute_embedding 的用例"：以前它会真发 HTTP（计费），
    # 现在返回固定维度向量 —— 对断言无影响（没有用例依赖真 embedding 的数值）。
    from app.rag import embedding as embedding_mod

    dim = settings_mod.EMBEDDING_DIM

    def _fake_embed_texts(texts):
        return [[0.01] * dim for _ in texts]

    def _fake_embed_query(text):
        return [0.01] * dim

    _fake_embed_texts._is_milvus_guard = True
    _fake_embed_texts._guard_name = "embed_texts"
    _fake_embed_query._is_milvus_guard = True
    _fake_embed_query._guard_name = "embed_query"
    monkeypatch.setattr(embedding_mod, "embed_texts", _fake_embed_texts)
    monkeypatch.setattr(embedding_mod, "embed_query", _fake_embed_query)
    yield


@pytest.fixture
def allow_register(monkeypatch):
    """把自助注册打开 —— **只有真的在测注册链路时才用**。

    注册默认是关的（`AUTH_ALLOW_REGISTER=False`），所以绝大多数用例跑的是
    "线上形态"。要测注册本身，显式声明这个 fixture，比在 conftest 里全局打开好：
    全局打开会让"注册被关掉"这件事永远没有用例守着。
    """
    from app.config import settings

    monkeypatch.setattr(settings, "AUTH_ALLOW_REGISTER", True)
    yield


@pytest.fixture
def make_user(client):
    """造一个用户并返回它的登录凭据。

    ⚠️ **刻意不走注册接口**：注册现在是**默认可关闭**的业务开关
    （`AUTH_ALLOW_REGISTER`），测试工厂如果依赖它，那么"改一个部署开关"
    就会波及 100 多条毫不相干的用例。这里直接写库 ——

    工厂的职责是"造出一份合法的测试数据"，不是"顺带验证注册链路"；
    注册链路由 `tests/test_auth.py:test_register_login_and_me` 专门守着。

    `role_code` 直接在建的时候就指定（以前是"先注册成 employee 再改 role_id"，
    现在是同一件事但更短）。
    """

    def _make(role_code: str = "employee") -> dict:
        username = "u" + uuid.uuid4().hex[:12]
        password = "secret123"

        with TestSessionLocal() as db:
            role = db.scalar(select(Role).where(Role.code == role_code))
            assert role is not None, f"角色 {role_code} 不存在"
            user = User(
                username=username,
                email=f"{username}@example.com",
                password_hash=hash_password(password),
                role_id=role.id,
            )
            db.add(user)
            db.commit()
            user_id = user.id

        token = client.post(
            "/api/auth/login", json={"username": username, "password": password}
        ).json()["data"]["access_token"]

        return {
            "id": user_id,
            "username": username,
            "password": password,
            "headers": {"Authorization": f"Bearer {token}"},
        }

    return _make


# ==================== 跨套件评测结果的形状夹具（Tasks 5 / 6 / 7） ====================
#
# 为什么放在 conftest 而不是各测试文件里：这三份用例吃的都是**同一个**结构
# —— `report.run_all` 从 Task 4 起产出的 `{backend, suites, requested_suites}`。
# 每个文件自己写一份假结果的话，"报告读的形状"就有三种版本：基线比较按 A 写、
# 门禁按 B 写、渲染按 C 写，红的时候分不清是实现错了还是夹具过期了，
# 而三个夹具互相矛盾时最坏的结果是"三条都绿、真实形状没人守"。
#
# 为什么不复用 `report.run_all` 的真返回值：那些用例要的是**可控的数字**
# （只有第二个套件泄漏、只有 manufacturing 退步），真跑一遍既连库又拿不到那种组合。
#
# 数字与 policy 的真实成绩故意不同（0.9 而不是 1.0）：真数字会把"数字对不对"的
# 断言混进形状测试里，而这里只保证形状。
# `manufacturing` 在 Task 9 才注册，所以这里的名字**不需要**注册表里有它 ——
# 被测的三个函数都只吃结果字典，不查注册表（唯一的例外见 report._has_distractors）。

SAMPLE_SUITES = ("policy", "manufacturing")


def _sample_tier1a(name: str, recall: float, *, groups: bool = False) -> dict:
    tier1a = {
        "tier": "1a", "suite": name, "k": 5,
        "recall_at_k": recall, "mrr": recall,
        "retired_leak_count": 0, "retired_leaks": [], "misses": [],
        "per_category": {"policy_fact": {"recall_at_k": recall, "n": 10}},
        "samples": {"graded": 10, "refusal": 2},
        "corpus_docs": 4,
        "engine": {
            "backend": "sqlite", "database": ":memory:",
            "keyword_path": "SQLite LIKE 子串匹配（只测了字面匹配，"
                            "与生产的全文检索不是同一条路）",
            "vector_path": "stub（本档只量关键词路）",
        },
    }
    if groups:
        # 🔴 逐字照 `harness.run_tier1a` → `harness._group_metrics` 的返回形状。
        # 只有 manufacturing 有干扰标注，所以 hard 组挂在这套上：policy 那两行
        # 要能渲染成"不适用"，而不是跟着有数字。
        # 键名不是装饰：`report._difficulty_cells` 读的就是 `recall_at_1` 这一个键，
        # 夹具与生产者形状一旦分叉，接线坏了渲染层照样"有数"（见 `_sample_tier1b`
        # 上方那段同样的事故）。
        tier1a["groups"] = {
            label: {
                "n": n, "recall_at_1": at1, "recall_at_k": atk, "mrr": atk,
                "samples": {"graded": n, "refusal": 0}, "retired_leak_count": 0,
            }
            for label, n, at1, atk in (
                ("hard", 20, recall - 0.20, recall - 0.10),
                ("normal", 40, recall, recall),
            )
        }
    return tier1a


def _sample_tier1b(name: str, recall: float, leak: int) -> dict:
    """🔴 逐字照 `harness.run_tier1b` 的返回形状，**一个键都不许多**。

    以前这里凭空多了一行 `"recall_at_1": …`。生产者不发这个键
    （`metrics.evaluate` 的返回里没有它，`run_tier1b` 的 `out = dict(primary)`
    因而只有 `recall_by_k`），它是 `report.slim_results` 从
    `arms[主臂].recall_by_k["1"]` 提炼出来的**基线侧**产物。
    放进"结果"夹具里，等于让 `compare_with_baseline` 那个 @1 循环在测试里走得通、
    在生产里全是空转 —— 症状是"重排把第一名弄丢了"退到 0.55 而门禁仍返回 0，
    且 1540 条用例全绿。夹具的唯一职责是**说实话**，包括"哪些键不存在"。
    """
    arms = {}
    for i, arm in enumerate(("vector", "vector+rerank", "hybrid", "hybrid+rerank")):
        arms[arm] = {
            "tier": "1b", "suite": name, "arm": arm, "k": 5,
            "recall_at_k": recall, "mrr": recall,
            "recall_by_k": {"1": recall - 0.05 * i, "3": recall, "5": recall},
            "retired_leak_count": leak, "retired_leaks": [], "misses": [],
            "per_category": {}, "samples": {"graded": 10, "refusal": 2},
            "rerank_actually_ran": "rerank" in arm,
        }
    return {
        **arms["hybrid+rerank"],
        "suite": name, "skipped": None, "arms": arms,
        "engine": {
            "backend": "mysql", "database": "enterprise_kb_eval",
            "vector_path": "real milvus", "keyword_path": "MySQL FULLTEXT ngram",
            "collection": f"document_chunks_eval_{name}",
            "embedding_model": "bge-m3", "vectors_written": 70,
            "rerank_model": "bge-reranker-v2-m3",
        },
    }


@pytest.fixture
def sample_results_two_suites():
    """`run_all` 的两套件结果。关键字按需变形，默认值 = "两套都跑成了"。

    `tier1b=True` 表示跑成了（给了指标字典）；传 `None` 表示**没跑**（报告与门禁
    都要能区分"没测"和"测了但全错"，所以这里必须能把 None 显式造出来）；
    传一个字典表示"就用这份"。做成三值而不是默认 None，是因为 Tasks 6/7 的大多数
    用例都需要一档真实存在的 Tier 1b 数字，只有个别用例要"没测"。
    """

    def _make(*, recall: float = 0.9, tier1b=True, groups: bool = False,
              tier1b_leak: int = 0) -> dict:
        suites = {}
        for name in SAMPLE_SUITES:
            t1b = _sample_tier1b(name, recall, tier1b_leak) if tier1b is True else tier1b
            suites[name] = {
                "tier1a": _sample_tier1a(name, recall, groups=groups and name == "manufacturing"),
                "tier1b": t1b,
                # 没跑要**说得出为什么没跑**：这份说明会进报告的未测清单
                "tier1b_skipped": None if t1b else "本次未请求 —— 要数字请加 --tier1b",
                "tier2": None,
            }
        return {
            "backend": "mysql" if tier1b else "sqlite",
            "suites": suites,
            "requested_suites": list(SAMPLE_SUITES),
        }

    return _make


@pytest.fixture
def sample_baseline():
    """schema 2 的基线文件内容：`{schema, suites: {name: {tier: slim}}}`。

    与 `sample_results_two_suites` 同源（同一套 builder、同一组默认数字），
    所以"默认对默认"必须比不出任何退步 —— 一旦两条夹具各写各的数字，
    `compare_with_baseline` 的"没退步"这条断言就会因为夹具漂移而红，
    而那种红会被误读成实现坏了。
    slim 的键形状（只有 5 个指标键）是**故意**比结果窄的：
    `backend` / `tier1b_skipped` 这类运行说明不进基线。
    ⚠️ `recall_at_1` 从 `recall_by_k["1"]` 取，不是从结果的顶层取 ——
    结果的顶层**没有**那个键（见 `_sample_tier1b` 的说明），基线侧才有，
    而"基线侧才有"正是 `report.slim_results` 的职责。它写错了由
    `test_the_baseline_fixture_is_the_shape_the_producer_writes` 当场红。
    """

    def _make(*, recall: float = 0.9, tier1b=True, tier1b_leak: int = 0) -> dict:
        suites = {}
        for name in SAMPLE_SUITES:
            t1a = _sample_tier1a(name, recall)
            t1b = _sample_tier1b(name, recall, tier1b_leak) if tier1b is True else None
            suites[name] = {
                "tier1a": {
                    "recall_at_k": t1a["recall_at_k"], "mrr": t1a["mrr"],
                    "recall_at_1": None, "retired_leak_count": 0,
                    "samples": t1a["samples"],
                },
                "tier1b": None if t1b is None else {
                    "recall_at_k": t1b["recall_at_k"], "mrr": t1b["mrr"],
                    "recall_at_1": (t1b["arms"]["hybrid+rerank"]["recall_by_k"] or {}).get("1"),
                    "retired_leak_count": t1b["retired_leak_count"],
                    "samples": t1b["samples"],
                },
                "tier2": None,
            }
        return {"schema": 2, "suites": suites}

    return _make
