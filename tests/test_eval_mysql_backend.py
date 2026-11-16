"""评测的 **MySQL 后端**：让关键词路真的走 FULLTEXT ngram 分支。

为什么要有这一档：Tier 1b 的报告里一直挂着一句"关键词路走的是 SQLite 的 LIKE 分支，
不是 MySQL ngram FULLTEXT"。那句话是真的，但也意味着**混合检索这个数字有一半没量过**
—— 生产上跑的是 FULLTEXT，而 `test_mysql_hybrid.py` 只验证了"召回语义与 LIKE 一致"，
没有验证"在真实语料 + 真实提词 + 真实融合与重排下结果一致"。

这里分两组：

* **不连库也跑**（默认套件）：后端分派、`create_all` 禁用、评测库 ≠ 业务库、
  口径字段来自实际方言而不是参数、清理只碰评测账号自己的行。
  这些是"接上真库之后最容易出事"的地方，放在没有库也能跑的一档，
  别人 clone 下来第一次就在守。
* **要真库**（`RUN_MYSQL_INTEGRATION=1`）：真跑一遍 Tier 1a，确认走的是 FULLTEXT 分支、
  跑完库里不残留评测行。

⚠️ 除了标了 `requires_mysql` 的那条，这个文件**不会**去连 MySQL，
所以默认套件在 MySQL 没起的时候照样全绿。唯一一次真实 socket 连接是
`test_an_unreachable_eval_database_exits_3_not_1` 打到一个 bind 了但**没 listen**
的回环端口 —— 那是要造真的连接失败，对面没有也不需要 MySQL。
"""

import os
import socket

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from urllib.parse import quote_plus

from app.config import settings
from app.db.base import Base
from app.models import Document, DocumentChunk, KnowledgeBase, Role, User
from app.models.document import STATUS_COMPLETED
from evaluation import dataset, harness, report

requires_mysql = pytest.mark.skipif(
    os.getenv("RUN_MYSQL_INTEGRATION") != "1",
    reason="需要真实 MySQL：设 RUN_MYSQL_INTEGRATION=1 才跑",
)


class FakeEngine:
    """只带方言名的假引擎 —— 让"按方言分派"在没有库时也能被测。"""

    def __init__(self, dialect: str):
        self.dialect = type("_D", (), {"name": dialect})()


def persistent_sqlite_engine():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(bind=engine)
    return engine


def persistent_sqlite_factory():
    """一块**能连用两次**的内存 SQLite。

    为什么要它：`build_session_factory()` 每次调用都换一座新库，于是"第二轮会不会撞
    唯一键""清理有没有清干净"这类问题在默认路径上永远不发生 —— 而它们在真 MySQL 上
    一定会发生。这一档就是专门造一个持久库。
    """
    return sessionmaker(bind=persistent_sqlite_engine(), autoflush=False, autocommit=False)


def seed_business_rows(factory) -> dict[str, int]:
    """造一份"别人的数据"：独立的 role/user/kb/document/chunk。

    清理函数要是写成整表 DELETE，这五行就跟着没了 —— 那正是 2026-10-14
    "测试删真库数据"那起事故的形状，所以这里必须留一份对照物。
    """
    with factory() as db:
        role = Role(code="ops", name="运维", description="业务角色，评测不该碰")
        db.add(role)
        db.flush()
        user = User(
            username="real_owner", email="real_owner@corp",
            password_hash="x", role_id=role.id,
        )
        db.add(user)
        db.flush()
        kb = KnowledgeBase(name="真实合同库", owner_id=user.id, is_public=False)
        db.add(kb)
        db.flush()
        doc = Document(
            knowledge_base_id=kb.id, uploader_id=user.id,
            filename="采购合同模板.md", stored_name="real-1.md",
            file_path="/uploads/1/real-1.md", file_type="md", file_size=10,
            status=STATUS_COMPLETED, chunk_count=1, char_count=4,
        )
        db.add(doc)
        db.flush()
        db.add(DocumentChunk(
            document_id=doc.id, chunk_index=0, page_number=None,
            content="合同正文", char_count=4,
        ))
        ids = {"role": role.id, "user": user.id, "kb": kb.id, "doc": doc.id}
        db.commit()
    return ids


# ==================== 1. 后端分派：不许"要 MySQL 却静默用了 SQLite" ====================


def test_unknown_backend_raises_instead_of_falling_back():
    """拼错后端必须当场报错。

    静默退回 SQLite 会怎样：`--mysql` 打错，评测照跑、报告照样出数，
    而"关键词路 = MySQL ngram FULLTEXT"这句话从此是假的，没人会去查。
    """
    with pytest.raises(harness.EvalBackendError) as exc:
        harness.build_session_factory("postgres")
    msg = str(exc.value)
    assert harness.EVAL_SQLITE in msg and harness.EVAL_MYSQL in msg, msg


def test_sqlite_is_the_default_backend():
    """默认必须是 SQLite。

    "任何人 clone 下来就能跑 Tier 1a"是这一档存在的理由；把默认换成 MySQL
    等于让所有没装库的人第一件事就是报错。
    """
    factory = harness.build_session_factory()
    assert factory.kw["bind"].dialect.name == harness.EVAL_SQLITE


def test_requested_backend_must_match_the_actual_dialect(monkeypatch):
    """`backend="mysql"` 而连上去的其实是 SQLite → 报错，而不是照跑。

    这条守的是**报告的可信度**：`engine.keyword_path` 敢写 "mysql fulltext"，
    唯一依据就是连接的真实方言。参数说了不算。
    """
    monkeypatch.setattr(harness, "build_mysql_engine", lambda: persistent_sqlite_engine())
    with pytest.raises(harness.EvalBackendError) as exc:
        harness.build_session_factory(harness.EVAL_MYSQL)
    assert "sqlite" in str(exc.value)


def test_mysql_backend_never_calls_create_all(monkeypatch):
    """MySQL 后端**不许** `create_all`。

    `create_all` 只会照模型建表，而 FULLTEXT ngram 索引只存在于迁移里
    （模型表达不了 `WITH PARSER ngram`）。用它建出来的库没有那条索引，
    `MATCH ... AGAINST` 直接报错 —— 建表的权威只能是迁移。这条与
    `test_migrations.py` 里"启动路径不许 create_all"是同一个口径。
    """
    called: list = []
    monkeypatch.setattr(Base.metadata, "create_all", lambda *a, **k: called.append(k))
    monkeypatch.setattr(harness, "build_mysql_engine", lambda: FakeEngine("mysql"))
    monkeypatch.setattr(harness, "check_eval_schema", lambda engine: None)

    harness.build_session_factory(harness.EVAL_MYSQL)
    assert called == [], "MySQL 后端不应出现 create_all"


def test_mysql_backend_checks_the_schema_before_returning_a_session(monkeypatch):
    """检查必须发生在**交出 sessionmaker 之前**，不是等第一次查询才炸。

    顺序重要：晚一步的话，`ingest` 会先往一个结构不对的库里灌一半数据再失败，
    留下的半成品让下一次运行报一个完全不相干的错。
    """
    order: list = []
    monkeypatch.setattr(harness, "build_mysql_engine", lambda: FakeEngine("mysql"))
    monkeypatch.setattr(harness, "check_eval_schema",
                        lambda engine: order.append("check"))
    harness.build_session_factory(harness.EVAL_MYSQL)
    assert order == ["check"], order


# ==================== 2. 隔离：评测库不能是业务库 ====================


def test_eval_database_default_is_not_the_business_database():
    """两个默认值就得不同，不靠"记得设环境变量"。

    名字相同的话 `ingest` 会往业务库灌二十几份假制度文档，
    而 `purge_eval_rows` 会按评测账号把旁边的真实数据一起删掉。
    """
    assert settings.EVAL_MYSQL_DATABASE != settings.MYSQL_DATABASE


def test_build_mysql_engine_refuses_the_business_schema(monkeypatch):
    """即使有人把 `EVAL_MYSQL_DATABASE` 设成业务库名，也要在连接之前拦掉。"""
    monkeypatch.setattr(settings, "EVAL_MYSQL_DATABASE", settings.MYSQL_DATABASE)
    with pytest.raises(harness.EvalBackendError) as exc:
        harness.build_mysql_engine()
    assert "业务库" in str(exc.value)


def test_eval_url_only_changes_the_database(monkeypatch):
    """连接串只换库名，账号/主机/端口/密码全部照旧 —— 且密码仍然要 URL 编码。

    单独测这条是因为 `mysql_url` 的 `quote_plus` 是踩过坑的（密码里有 @ 会把 host
    解析错位）。评测 URL 是把拼接又写了一遍，那一遍同样容易漏掉编码。
    """
    monkeypatch.setattr(settings, "MYSQL_PASSWORD", "p@ss/w#rd")
    monkeypatch.setattr(settings, "MYSQL_USER", "u ser")
    eval_url = make_url(settings.eval_mysql_url)
    prod_url = make_url(settings.mysql_url)

    assert eval_url.database == settings.EVAL_MYSQL_DATABASE
    assert prod_url.database == settings.MYSQL_DATABASE
    assert (eval_url.username, eval_url.password, eval_url.host, eval_url.port) == (
        prod_url.username, prod_url.password, prod_url.host, prod_url.port
    )
    assert quote_plus(settings.MYSQL_PASSWORD) in settings.eval_mysql_url


# ==================== 3. schema 前置检查：报错要能照做 ====================


def test_schema_check_demands_upgrade_when_not_at_head(monkeypatch):
    """没升到 head → 提示要执行的那句命令，而不是抛一堆建表错误。

    理由与 `test_migrations.py::_assert_database_is_at_head` 完全一样：
    `compare_metadata` 那类"结构不一致"看着像模型写错了，真因只是库没升上去。
    """
    monkeypatch.setattr(harness, "read_schema_state",
                        lambda engine: ("d9e4f1a2b3c5", True))
    with pytest.raises(harness.EvalBackendError) as exc:
        harness.check_eval_schema(FakeEngine("mysql"))
    assert "alembic upgrade head" in str(exc.value)
    assert settings.EVAL_MYSQL_DATABASE in str(exc.value), "得说清在哪个库上执行"


def test_schema_check_demands_the_fulltext_index(monkeypatch):
    """缺 FULLTEXT 索引 → 明确点名它。

    不是洁癖：索引不在，`MATCH ... AGAINST` 报 1191，而 MySQL 那句原文
    ("Can't find FULLTEXT index matching the column list") 会让人以为是模型写错了；
    真因是这个库没跑过迁移。
    """
    monkeypatch.setattr(harness, "read_schema_state",
                        lambda engine: (harness.migration_head(), False))
    with pytest.raises(harness.EvalBackendError) as exc:
        harness.check_eval_schema(FakeEngine("mysql"))
    assert harness.FULLTEXT_INDEX in str(exc.value)


def test_schema_check_passes_when_at_head_with_the_index(monkeypatch):
    """两个条件都满足时不该报错 —— 否则上面两条只测了异常路径。"""
    monkeypatch.setattr(harness, "read_schema_state",
                        lambda engine: (harness.migration_head(), True))
    harness.check_eval_schema(FakeEngine("mysql"))


def test_schema_check_reads_the_index_from_the_actual_schema():
    """`information_schema` 的查询必须按**当前库**过滤，并且落在正确的表/索引上。

    不带 `table_schema = DATABASE()` 的话，别的库里同名的 FULLTEXT 索引会让这里
    误判"索引在"（本机 MySQL 上有二十几个别的项目的库，`document_chunks` 这种
    表名撞上一点都不奇怪）。这条不连库，只验发出去的 SQL 长什么样。
    """
    seen: list = []
    engine = FakeEngine("mysql")
    engine.connect = lambda: _FakeConnection(seen)

    revision, has_fulltext = harness.read_schema_state(engine)

    assert revision is None and has_fulltext is False
    ft = [s for s, _p in seen if "information_schema" in s]
    assert len(ft) == 1, seen
    assert "DATABASE()" in ft[0].upper()
    params = [p for _s, p in seen if p]
    assert params and params[0] == {
        "tbl": harness.FULLTEXT_TABLE, "idx": harness.FULLTEXT_INDEX
    }, params


class _FakeResult:
    def __init__(self, value):
        self._value = value

    def scalars(self):
        return self

    def first(self):
        return self._value

    def scalar(self):
        return self._value


class _FakeConnection:
    """只记账的 Connection 替身：记录执行过的 SQL 与参数，返回"什么都没有"。"""

    def __init__(self, seen: list):
        self._seen = seen

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self._seen.append((str(sql), params))
        return _FakeResult(None)


# ==================== 4. 口径自报：字段来自连接，不来自参数 ====================


def test_keyword_path_label_names_the_branch_it_actually_is():
    """标签要说真话：SQLite 那一支永远不许出现 "fulltext"。

    这句是整个改动的目的所在 —— 标签写错，"去掉限定语"的动机本身就没了。
    """
    assert "fulltext" not in harness.keyword_path_label(harness.EVAL_SQLITE).lower()
    assert "like" in harness.keyword_path_label(harness.EVAL_SQLITE).lower()
    assert "fulltext" in harness.keyword_path_label(harness.EVAL_MYSQL).lower()
    assert harness.keyword_path_label("sqlite") != harness.keyword_path_label("mysql")


def test_both_tiers_derive_the_label_from_the_connection_dialect(monkeypatch):
    """`engine.keyword_path` 必须由**实测方言**推出来。

    做法：把标签函数换成记账的，跑一遍看它收到的参数。直接断言字符串等于
    "sqlite" 抓不到"拿参数拼字符串"这种写法 —— 而那种写法正是上面那条防不住的。
    """
    seen: list = []
    real = harness.keyword_path_label
    monkeypatch.setattr(harness, "keyword_path_label",
                        lambda d: seen.append(d) or real(d))
    with monkeypatch.context() as m:
        m.setattr(settings, "EMBEDDING_API_KEY", "test-key")
        m.setattr(harness, "embed_corpus", lambda factory, collection: 42)
        m.setattr(harness, "purge_eval_rows", lambda factory: {})
        m.setattr(harness.vector_service, "search", lambda *a, **k: {
            "results": [], "reranked": False, "skipped_orphans": 0,
            "dropped_non_current": 0,
        })
        m.setattr(harness.vector_store, "ensure_collection", lambda: None)
        m.setattr(harness.vector_store, "delete_by_kb", lambda kb: 0)
        harness.run_tier1b(dataset.suite("policy"), k=5)
    harness.run_tier1a(dataset.suite("policy"), k=5)

    assert "sqlite" in seen, seen
    assert len(seen) >= 2, "两档都要自报口径"


def test_metric_block_carries_backend_and_database():
    """`engine` 里要同时有 backend 与库名 —— 只有 "mysql" 不够复核。

    两个 schema 名只差一个后缀，出事时要能一眼看出当时连的是哪个。
    """
    out = harness.run_tier1a(dataset.suite("policy"), k=5)
    assert out["engine"]["backend"] == harness.EVAL_SQLITE
    assert out["engine"]["database"]
    assert "fulltext" not in out["engine"]["keyword_path"].lower()


# ==================== 5. 清理：只碰评测账号名下的行 ====================


def test_purge_removes_eval_rows_and_leaves_business_rows():
    """清理必须按"评测账号名下的行"删，**不是整表 DELETE**。

    整表删在这台机器上是灾难性的：本机 MySQL 里还有二十几个别的项目的库，
    业务 schema 的 `documents` 里有真实数据。这条就是那起事故的正面镜像。
    """
    factory = persistent_sqlite_factory()
    business = seed_business_rows(factory)
    harness.ingest(factory, dataset.suite("policy"))

    removed = harness.purge_eval_rows(factory)

    with factory() as db:
        assert db.scalar(select(Document.id).where(
            Document.knowledge_base_id == business["kb"])) == business["doc"]
        assert db.scalar(select(KnowledgeBase.id).where(
            KnowledgeBase.name == "真实合同库")) == business["kb"]
        assert db.scalar(select(User.id).where(User.username == "real_owner"))
        assert db.scalar(select(Role.id).where(Role.code == "ops"))
        assert db.scalar(select(DocumentChunk).where(
            DocumentChunk.document_id == business["doc"])) is not None
        # 评测那批：账号、库、文档全没了
        assert db.scalar(select(User.id).where(
            User.username == harness.EVAL_USERNAME)) is None
        assert db.scalar(select(KnowledgeBase.id).where(
            KnowledgeBase.name == harness.EVAL_KB_NAME)) is None
        assert db.scalar(select(Document.id).where(
            Document.knowledge_base_id != business["kb"])) is None

    assert removed["chunks"] > 0 and removed["documents"] > 0
    assert removed["knowledge_bases"] == 1 and removed["users"] == 1


def test_purge_is_safe_to_call_on_an_empty_database():
    """库里没有评测行时不该报错（第一次跑就是这种情况）。"""
    factory = persistent_sqlite_factory()
    seed_business_rows(factory)
    assert harness.purge_eval_rows(factory)["documents"] == 0


def test_second_ingest_without_a_purge_hits_a_unique_key():
    """不先清就重灌会撞唯一键 —— 这条是"为什么 purge 必须排在 ingest 前面"的证据。

    `roles.code` / `users.username` / `knowledge_bases.name` 都是 unique，而 `ingest`
    每次都用同一组固定名字。上一轮崩在中途留下的行会让这一轮报 IntegrityError，
    看起来像"评测坏了"，真因只是垃圾没清。没有这条用例，前置清理就成了一句
    "看起来更严谨"的多余代码，迟早被人删掉。
    """
    factory = persistent_sqlite_factory()
    harness.ingest(factory, dataset.suite("policy"))
    with pytest.raises(IntegrityError):
        harness.ingest(factory, dataset.suite("policy"))


def test_eval_database_purges_leftovers_before_ingest(monkeypatch):
    """上一轮的残留要在这一轮灌数据之前清掉，而不是之后。

    只有 finally 里清是不够的：进程被 Ctrl-C / 断电杀掉的那次不会走到 finally。
    """
    order: list = []
    real_ingest, real_purge = harness.ingest, harness.purge_eval_rows
    monkeypatch.setattr(harness, "ingest",
                        lambda f, s: order.append("ingest") or real_ingest(f, s))
    monkeypatch.setattr(harness, "purge_eval_rows",
                        lambda f: order.append("purge") or real_purge(f))

    factory = persistent_sqlite_factory()
    monkeypatch.setattr(harness, "build_session_factory", lambda backend=None: factory)
    with harness.eval_database(harness.EVAL_SQLITE, dataset.suite("policy")):
        pass
    assert order.index("purge") < order.index("ingest"), order


def test_eval_database_context_purges_on_exit(monkeypatch):
    """出去时把评测行删掉 —— 真 MySQL 上唯一的收尾手段。"""
    factory = persistent_sqlite_factory()
    monkeypatch.setattr(harness, "build_session_factory", lambda backend=None: factory)

    with harness.eval_database(
        harness.EVAL_SQLITE, dataset.suite("policy")
    ) as f:
        with f() as db:
            assert db.scalar(select(Document.id)) is not None
    with factory() as db:
        assert db.scalar(select(Document.id)) is None, "退出后评测行还在"


def test_ingest_happens_inside_the_context():
    """`eval_database` 交出来的库必须**已经灌好语料**。

    否则调用方拿到一个空库、recall 全 0，报出来像"检索崩了"。
    """
    with harness.eval_database(
        harness.EVAL_SQLITE, dataset.suite("policy")
    ) as factory:
        with factory() as db:
            assert db.scalar(select(Document.id)) is not None


# ==================== 6. CLI 与报告 ====================


def test_report_uses_the_engine_block_for_its_own_caveats():
    """报告里"量的是哪条路"这句话必须由 harness 的字段生成。

    以前那是手写的标题："## Tier 1a —— 关键词路（SQLite，零外部依赖）"。
    上 `--mysql` 之后那句话当场变成假话，而且假在最显眼的一行 —— 报告是这一层
    唯一的对外交付面，它自己写口径就等于既当运动员又当裁判。
    """
    results = _two_layer(harness.EVAL_SQLITE, tier1a=harness.run_tier1a(dataset.suite("policy"), k=5))
    md = report.render_markdown(results, [])

    assert harness.keyword_path_label(harness.EVAL_SQLITE) in md
    assert "LIKE" in md
    assert "零外部依赖" not in md


def test_the_same_renderer_says_fulltext_for_a_mysql_shape():
    """同一段渲染代码喂 MySQL 的形状就要出现 FULLTEXT —— 证明它不是写死的。

    不真连库：把 `engine` 块换成 MySQL 那一支的字段即可，这一条测的是渲染层
    "只转录、不判断"。
    """
    t1 = harness.run_tier1a(dataset.suite("policy"), k=5)
    t1["engine"] = {
        "backend": harness.EVAL_MYSQL,
        "database": settings.EVAL_MYSQL_DATABASE,
        "keyword_path": harness.keyword_path_label(harness.EVAL_MYSQL),
    }
    md = report.render_markdown(_two_layer(harness.EVAL_MYSQL, tier1a=t1), [])
    assert "FULLTEXT" in md
    assert "LIKE" not in md


def test_engine_lines_transcribe_only_and_skip_non_dict():
    """`engine` 是 None（该档没跑起来）时渲染层不该崩，也不该编出一句话。"""
    assert report._engine_lines(None) == []
    assert report._engine_lines("旧格式的字符串") == []
    lines = report._engine_lines({"backend": "mysql", "keyword_path": "k"})
    assert lines == ["- backend：mysql", "- keyword_path：k"]


def test_backend_flag_defaults_to_sqlite():
    assert report.backend_from_argv([]) == harness.EVAL_SQLITE


def test_backend_flag_reads_mysql():
    assert report.backend_from_argv(["--mysql"]) == harness.EVAL_MYSQL


def test_run_all_threads_the_backend_to_every_tier(monkeypatch):
    """后端要传到**每一档**，不能只有 Tier 1a 换。

    只换一半的话，报告里 Tier 1a 是真 MySQL、Tier 1b 还是 LIKE，而两档的数字并排
    放在同一张表上 —— 读的人不会知道它们量的不是同一条关键词路。
    """
    seen: list = []
    monkeypatch.setattr(harness, "run_tier1a",
                        lambda s, k=5, backend=None: seen.append(("1a", backend)) or _slim())
    monkeypatch.setattr(harness, "run_tier1b",
                        lambda s, k=5, backend=None: seen.append(("1b", backend)) or {"skipped": "x"})

    out = report.run_all(backend=harness.EVAL_MYSQL)
    assert set(seen) == {("1a", harness.EVAL_MYSQL), ("1b", harness.EVAL_MYSQL)}, seen
    assert out["backend"] == harness.EVAL_MYSQL


# ==================== 免费档不许花钱：跑不跑由意图决定，不由"能不能跑"决定 ====================
#
# 2026-10-27 实测踩到的：`python -m evaluation.report`（verify.sh 的第二档门禁）在这台
# 机器上真的去打 embedding 了。判据当时只有"有没有 key / Milvus 通不通"，
# 于是**环境越齐全、门禁越贵越慢越容易炸** —— 而 CI 跑在什么都没有的 runner 上，
# 永远碰不到这条路径。承诺"没装外部服务也能跑"的那一档，不该因为服务装了就改性质。


def test_vector_tier_requested_is_about_the_command_not_the_environment():
    assert report.vector_tier_requested([]) is False
    assert report.vector_tier_requested(["--update-baseline"]) is False
    # `--mysql` 是"我要真数字"的既有显式信号，保持它就能不改动用法
    assert report.vector_tier_requested(["--mysql"]) is True
    # 想在 SQLite 语料上量真向量路（LIKE + 真 Milvus）的人，得有办法单独要
    assert report.vector_tier_requested(["--tier1b"]) is True


def test_run_all_does_not_run_the_paid_vector_tier_by_default(monkeypatch):
    """🔴 默认调用一条 embedding 请求都不许发。"""
    called: list = []
    monkeypatch.setattr(harness, "run_tier1a", lambda s, k=5, backend=None: _slim())
    monkeypatch.setattr(
        harness, "run_tier1b", lambda s, k=5, backend=None: called.append(backend) or {}
    )

    out = report.run_all(backend=harness.EVAL_SQLITE)
    assert called == [], "免费档去跑了要花钱的 Tier 1b"
    # 逐套件断言，不给"只把第一个套件的档位设成 None"留门：
    # 结果按套件分层之后，`out["tier1b"]` 这种扁平读法本身就是错的。
    assert all(t["tier1b"] is None for t in out["suites"].values()), out["suites"]
    # 没跑必须**说得出为什么没跑**，还得给出怎么要：静默缺席就是下一张假报告的开始
    assert all("--tier1b" in (t["tier1b_skipped"] or "") for t in out["suites"].values()), out


def test_run_all_runs_the_paid_tier_only_when_asked_on_sqlite(monkeypatch):
    seen: list = []
    monkeypatch.setattr(harness, "run_tier1a", lambda s, k=5, backend=None: _slim())
    monkeypatch.setattr(
        harness, "run_tier1b",
        lambda s, k=5, backend=None: seen.append(backend) or {"skipped": "x"},
    )

    out = report.run_all(backend=harness.EVAL_SQLITE, with_vector_tier=True)
    assert seen == [harness.EVAL_SQLITE] * len(out["suites"]), seen
    assert all(t["tier1b_skipped"] == "x" for t in out["suites"].values()), out


def test_main_wires_the_command_into_run_all(monkeypatch, tmp_path):
    """🔴 接线守卫：`--tier1b` 要从 argv 一路走到 `run_all(with_vector_tier=...)`。

    上面三条都是**直接调 run_all**，所以 `main()` 里少传一个参数时它们全绿 ——
    而用户敲的那条命令会静默退回"不跑"。这类缝只能单独钉。
    ⚠️ 三个写盘路径全钉到 tmp：测试不许覆盖 docs/ 里的真报告，也不许碰基线。
    """
    captured: dict = {}

    def fake_run_all(k=5, backend=None, with_vector_tier=None, suites=None):
        captured["backend"] = backend
        captured["with_vector_tier"] = with_vector_tier
        captured["suites"] = suites
        return _two_layer(backend, tier1a=_slim(), tier1b_skipped="x")

    monkeypatch.setattr(report, "run_all", fake_run_all)
    monkeypatch.setattr(report, "DOCS_DIR", tmp_path)
    monkeypatch.setattr(report, "RESULTS_DIR", tmp_path / "results")
    monkeypatch.setattr(report, "BASELINE_FILE", tmp_path / "baseline.json")

    assert report.main(["--tier1b"]) == 0
    assert captured["with_vector_tier"] is True, captured
    assert captured["backend"] == harness.EVAL_SQLITE, captured
    # 不给 `--suite` 时必须传 **None**（= 全部注册套件），不能在这里替它填一个默认值：
    # `main` 里写一次 `suites or ("policy",")` 就等于把"新套件静默不跑"重新装回命令行。
    assert captured["suites"] is None, captured

    assert report.main(["--tier1b", "--suite", "policy"]) == 0
    assert captured["suites"] == ("policy",), captured


def test_a_stale_eval_schema_exits_3_not_1(monkeypatch, tmp_path, capsys):
    """🔴 后端配错要说"这次没跑起来"（3），不许以未捕获异常冒充硬门禁失败（1）。

    走的是**真实报错点**而不是替身抛异常：`--mysql` + 评测库还停在上一版迁移。
    本分支自己加了 `e8a1c4f7b902`，于是"代码 head 往前走、评测库没升"是下一次
    `--mysql` 就会撞上的形状（Task 17 的第一步），不是假想的边角。
    `check_eval_schema` 抛 `EvalBackendError`，穿过 `eval_database` 与 `run_all`；
    `main` 接不住时进程以 **1** 退出，而 1 在这份工具里的意思是"非现行文档被召回"。
    """
    ingest_calls: list = []
    monkeypatch.setattr(harness, "build_mysql_engine", lambda: FakeEngine("mysql"))
    monkeypatch.setattr(
        harness, "read_schema_state", lambda engine: ("a7f1c93d5b28", True)
    )
    monkeypatch.setattr(
        harness, "run_tier1b", lambda s, k=5, backend=None: {"skipped": "x"}
    )
    monkeypatch.setattr(harness, "ingest", lambda *a, **k: ingest_calls.append(a))
    monkeypatch.setattr(report, "BASELINE_FILE", tmp_path / "baseline.json")
    monkeypatch.setattr(report, "DOCS_DIR", tmp_path / "docs")
    monkeypatch.setattr(report, "RESULTS_DIR", tmp_path / "results")

    assert report.main(["--mysql", "--suite", "policy"]) == 3
    printed = capsys.readouterr().out
    # 报错里那句能照做的提示必须原样到人眼前，而不是换成一句"后端错误"
    assert "alembic upgrade head" in printed, printed
    assert ingest_calls == [], "后端还没验就把语料灌了"
    assert not (tmp_path / "results").exists(), "一次没跑起来的运行不该留下结果文件"
    assert not (tmp_path / "docs").exists(), "同上，报告也不写"


def test_a_real_leak_still_exits_1_through_the_same_entry(monkeypatch, tmp_path):
    """上一条的**正面对照**：真泄漏仍必须是 1。

    接后端错误的 handler 若写成 `except Exception`、或顺手把它翻成 3，
    这条会红 —— 两种失败不许共用一个红色信号，也不许互相吞掉。
    """
    leaked = {**_slim(), "retired_leak_count": 1}
    monkeypatch.setattr(
        report, "run_all",
        lambda **kw: _two_layer(harness.EVAL_MYSQL, tier1a=leaked),
    )
    monkeypatch.setattr(report, "BASELINE_FILE", tmp_path / "baseline.json")
    monkeypatch.setattr(report, "DOCS_DIR", tmp_path / "docs")
    monkeypatch.setattr(report, "RESULTS_DIR", tmp_path / "results")

    assert report.main(["--mysql"]) == 1


def test_an_unexpected_crash_is_not_disguised_as_a_missing_dependency(monkeypatch, tmp_path):
    """上一条 handler 接的是**类型**，不是"任何异常"。

    放宽成 `except Exception` 的话，`run_all` 里的真 bug 会被翻成 3
    （"依赖缺失 / 后端配错，没跑起来"）—— 一句关于原因的假话，而且 traceback 没了，
    修的人连栈都看不到。3 只留给"这次运行 / 这台机器配错了"，真 bug 要响。
    """
    def boom(**kw):
        raise RuntimeError("run_all 里的真 bug")

    monkeypatch.setattr(report, "run_all", boom)
    monkeypatch.setattr(report, "BASELINE_FILE", tmp_path / "baseline.json")
    monkeypatch.setattr(report, "DOCS_DIR", tmp_path / "docs")
    monkeypatch.setattr(report, "RESULTS_DIR", tmp_path / "results")

    with pytest.raises(RuntimeError, match="run_all 里的真 bug"):
        report.main([])


def test_an_unreachable_eval_database_exits_3_not_1(monkeypatch, tmp_path, capsys):
    """🔴 库**连不上**也是"这次没跑起来"（3），不许以未捕获异常冒充硬门禁失败（1）。

    上一条挡的是"连上了但结构不对"，这一条挡的是"根本没连上"：五种 typed 配错
    都在 `read_schema_state` **之后**才判得到，而连接失败发生在它里面第一句
    `engine.connect()` —— 于是 `OperationalError` 绕过全部 typed 分支直接冒出 `main`。
    2026-11-16 实测撞到：本机 `MySQL80` 服务是 Stopped，`--mysql` 以 **1** 退出，
    而 1 在这份工具里的意思是"非现行文档被召回"。一次服务没起，报成一次质量事故。

    造的是**真错误**而不是替身抛异常：回环上 bind 一个端口但**不 listen**，
    操作系统对它的 connect 一律回 10061，pymysql 翻成 2003。socket 全程握着，
    所以不存在"端口被别人抢走"的竞态，也不需要本机真的装着 MySQL。
    """
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        monkeypatch.setattr(settings, "MYSQL_HOST", "127.0.0.1")
        monkeypatch.setattr(settings, "MYSQL_PORT", port)
        monkeypatch.setattr(settings, "MYSQL_PASSWORD", "sentinel-do-not-print")
        monkeypatch.setattr(report, "BASELINE_FILE", tmp_path / "baseline.json")
        monkeypatch.setattr(report, "DOCS_DIR", tmp_path / "docs")
        monkeypatch.setattr(report, "RESULTS_DIR", tmp_path / "results")

        assert report.main(["--mysql", "--suite", "policy"]) == 3

    printed = capsys.readouterr().out
    assert str(port) in printed, f"得说清连的是哪个端口，否则人不知道该去看谁：{printed}"
    assert settings.EVAL_MYSQL_DATABASE in printed, "得说清是哪个评测 schema"
    assert "sentinel-do-not-print" not in printed, "报错把数据库密码印出来了"
    assert not (tmp_path / "results").exists(), "一次没跑起来的运行不该留下结果文件"
    assert not (tmp_path / "docs").exists(), "同上，报告也不写"


def _slim() -> dict:
    """一个够 `report` 用的 Tier 1a 返回体。"""
    return {
        "tier": "1a", "k": 5, "recall_at_k": 1.0, "mrr": 1.0,
        "per_category": {}, "samples": {"graded": 1, "refusal": 0},
        "retired_leak_count": 0, "retired_leaks": [], "misses": [],
        "suite": "policy",
        "engine": {"backend": harness.EVAL_MYSQL, "database": "eval",
                   "keyword_path": harness.keyword_path_label(harness.EVAL_MYSQL)},
    }


def _two_layer(backend: str, tier1a: dict, tier1b=None,
               tier1b_skipped: str = "未运行") -> dict:
    """按 Task 4 的形状搭一份结果 —— 档位住在 `suites[套件名]` 里面。

    为什么这里自己拼而不调 `report.run_all`：这两条渲染用例喂的是**手改过的 `engine` 块**
    （MySQL 那一支的字段），真跑一遍拿不到那个形状。形状契约本身由
    `tests/test_eval_suite_isolation.py::test_results_shape_has_suites_key` 钉着，
    本文件只借它的骨架。
    """
    return {
        "backend": backend,
        "suites": {"policy": {
            "tier1a": tier1a, "tier1b": tier1b,
            "tier1b_skipped": tier1b_skipped, "tier2": None,
        }},
        "requested_suites": ["policy"],
    }


# ==================== 7. 真库（默认跳过） ====================


@requires_mysql
def test_tier1a_on_real_mysql_uses_the_fulltext_branch():
    """真跑一遍 Tier 1a：口径必须是 FULLTEXT，跑完库里不残留评测行。

    这条是整个改动的验收。任何一条不成立，"混合检索在真 MySQL 上量过了"这句话
    就不能写进报告。
    """
    out = harness.run_tier1a(dataset.suite("policy"), k=5, backend=harness.EVAL_MYSQL)
    assert "fulltext" in out["engine"]["keyword_path"].lower()
    assert out["engine"]["backend"] == harness.EVAL_MYSQL
    assert out["samples"]["graded"] > 0
    assert out["retired_leak_count"] == 0

    factory = harness.build_session_factory(harness.EVAL_MYSQL)
    with factory() as db:
        assert db.scalar(select(Document.id).join(
            User, User.id == Document.uploader_id
        ).where(User.username == harness.EVAL_USERNAME)) is None, "评测文档没删干净"
        assert db.scalar(select(KnowledgeBase.id).where(
            KnowledgeBase.name == harness.EVAL_KB_NAME)) is None
