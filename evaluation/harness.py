"""评测执行器：把语料灌进一个独立库，然后走**产品自己的检索链路**取结果。

刻意不重写一套检索 —— 那样评测的就不是线上那条路了。唯一的替身是"这台机器上
没有的东西"（Milvus 与 embedding API），而且只替向量那一路，关键词路、融合、
`_hydrate` 的时效复核全部是真的。

分层与运行条件：

  Tier 1a  本文件的 `run_tier1a`：SQLite + 关键词路，零外部依赖，任何人 clone 就能跑。
  Tier 1b  需要 `EMBEDDING_API_KEY` + 可达的 Milvus（见 `evaluation/README.md` 的状态表）。

两个后端：`backend="sqlite"`（默认）与 `backend="mysql"`（真连 `EVAL_MYSQL_DATABASE`）。
关键词路在 MySQL 上走的是 `MATCH ... AGAINST` + ngram 全文索引，也就是生产那一条；
SQLite 上走的是 LIKE 子串匹配。**每档结果里的 `engine` 块都自报当时量的是哪一条**
（见 `keyword_path_label`），所以数字不会被读得比实际更大。
"""

from __future__ import annotations

from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine, delete as sa_delete, select, text as sa_text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings
from app.core.security import hash_password
from app.db.base import Base
from app.models import Document, DocumentChunk, KnowledgeBase, Role, User
from app.models.document import STATUS_COMPLETED
from app.rag import embedding, splitter, vector_store
from app.rag.vector_store import ChunkVector
from app.repositories import document_chunk_repository, document_repository
from app.services import vector_service
from evaluation import dataset, difficulty, metrics

EVAL_KB_NAME = "评测语料库"
EVAL_USERNAME = "evalbot"

# 本模块不再持有任何语料常量：语料、用例、时效设定都从传进来的套件取
# （`dataset.SUITES` 是唯一来源）。
# ⏳ Task 1 那条注释说"还剩一处隐式 policy"，那是错的 —— 当时 `evaluation/` 里就有两处
# （这里一处、`tier2.py` 一处）。Task 2 删掉 `POLICY` 常量后还剩四处**显式**的
# `dataset.suite("policy")`：本文件的 `run_tier1b` 与本文件的 `__main__`、
# `report.run_all`、`tier2.run_tier2`。区别在于形状：签名里一个默认值都没有，
# 套件名是写死在调用点的字面量，grep `suite("policy")` 就能全部数清。
# 🔴 Task 4 之后本文件只剩 `tier2.py:run_tier2` 那一处写死，而那是**计划决定的形状**：
# Tier 2 每条用例都要打一次模型，跑一臂就是 policy 那 83 条 = 最多 83 次真请求，
# 本计划不让它进跨套件矩阵
# （要数字请直接调 `evaluation.tier2.run_tier2`）。判据仍然成立：`suite("policy")`
# 只出现在调用点，不在任何签名里 —— 由
# `tests/test_eval_suites.py::test_the_suite_parameter_never_gets_a_default` 守着。

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# ==================== 后端选择 ====================

EVAL_SQLITE = "sqlite"
EVAL_MYSQL = "mysql"
BACKENDS = (EVAL_SQLITE, EVAL_MYSQL)

# 全文索引的名字与迁移对得上（d9e4f1a2b3c5）。模型表达不了 `WITH PARSER ngram`，
# 所以这张索引**只可能来自迁移** —— 它不在，就说明这个库不是迁移建出来的。
FULLTEXT_INDEX = "ix_document_chunks_content_ft"
FULLTEXT_TABLE = "document_chunks"


class EvalBackendError(RuntimeError):
    """评测后端配错。

    用 `RuntimeError` 而不是 `AppException`：这是"这次运行/这台机器"的问题，
    不属于任何一次 HTTP 请求，不该带 ErrorCode 那套语义。
    """


def keyword_path_label(dialect: str) -> str:
    """这一轮关键词路量的是哪一条分支 —— 报告里那句限定语的**唯一来源**。

    刻意让两个标签互斥（SQLite 那个不出现 "fulltext" 字样）：报告把这句话直接印出来，
    写成"不是全文索引"这种否定句式最容易被人扫成"大概测过了"。
    """
    if dialect == EVAL_MYSQL:
        return f"MySQL {FULLTEXT_INDEX}（FULLTEXT ngram，与生产同一条路）"
    return "SQLite LIKE 子串匹配（只测了字面匹配，与生产的全文检索不是同一条路）"


def _db_label(engine) -> str:
    """结果里留下的库标识。

    ⚠️ 不能图省事写 `str(engine.url)`：连接串里带着密码，而评测结果会写成
    `evaluation/results/*.json` 提交进仓库。
    """
    if engine.dialect.name == EVAL_SQLITE:
        return ":memory:"
    return make_url(engine.url).database or "?"


@lru_cache
def migration_head() -> str:
    """代码里的迁移 head。

    从**项目根**的 alembic.ini 取（`%(here)s` 已经让 alembic 自己解析路径），
    所以从别的目录跑评测也一样。
    """
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    return ScriptDirectory.from_config(
        Config(str(PROJECT_ROOT / "alembic.ini"))
    ).get_current_head()


def build_mysql_engine():
    """连评测 schema。

    🔴 这里挡的是"评测库名 == 业务库名"：`ingest` 灌二十几份假文档、
    `purge_eval_rows` 按评测账号删行，两件事一旦作用在业务 schema 上，
    丢的是真实数据。默认值已经分开，这一层挡的是有人把它改回去。

    连不上（服务没起 / 端口指错 / 密码错 / schema 不存在）也在这里收口：
    `check_eval_schema` 那几条 typed 判据都要先连上才判得到，连接失败发生在
    `read_schema_state` 的第一句 `engine.connect()`，不收口就会绕过全部 typed 分支
    冒出 `main` —— 一次服务没起被报成一次硬门禁失败（退出码 1）。
    """
    if settings.EVAL_MYSQL_DATABASE == settings.MYSQL_DATABASE:
        raise EvalBackendError(
            f"EVAL_MYSQL_DATABASE 与 MYSQL_DATABASE 都是 {settings.MYSQL_DATABASE!r}："
            "评测会灌语料、再按评测账号删自己名下的行，两个库名撞上一次就会作用在业务库上。"
            "把 EVAL_MYSQL_DATABASE 改回独立的评测 schema（默认 enterprise_kb_eval）。"
        )
    engine = create_engine(settings.eval_mysql_url, pool_pre_ping=True)
    try:
        with engine.connect():
            pass
    except SQLAlchemyError as exc:
        # 只印 exc.orig（驱动原话）而不是 URL：URL 里带着密码
        raise EvalBackendError(
            f"连不上评测库 {settings.EVAL_MYSQL_DATABASE!r}"
            f"（{settings.MYSQL_HOST}:{settings.MYSQL_PORT}）：{exc.orig}。"
            "先确认 MySQL 服务/容器在跑、MYSQL_HOST 与 MYSQL_PORT 指的就是它、"
            "以及这个 schema 已经建出来。"
        ) from exc
    return engine


def read_schema_state(engine) -> tuple[str | None, bool]:
    """读评测库的两件前置事实：`(迁移版本, 全文索引在不在)`。

    查 `information_schema` 时必须带 `table_schema = DATABASE()`：本机 MySQL 上有
    二十几个**别的项目**的库，`document_chunks` + 同名索引并不罕见，不带这个条件
    会把"别的库有"读成"这个库有"。
    """
    with engine.connect() as conn:
        try:
            revision = conn.execute(
                sa_text("SELECT version_num FROM alembic_version")
            ).scalars().first()
        except SQLAlchemyError:
            # 表根本不存在（这个 schema 只是被 create_all 过、或全新建的）
            revision = None
        fulltext = bool(conn.execute(
            sa_text(
                "SELECT COUNT(*) FROM information_schema.statistics "
                "WHERE table_schema = DATABASE() "
                "AND table_name = :tbl AND index_name = :idx"
            ),
            {"tbl": FULLTEXT_TABLE, "idx": FULLTEXT_INDEX},
        ).scalar())
    return revision, fulltext


def check_eval_schema(engine) -> None:
    """MySQL 后端的前置检查：**先给一句能照做的提示**，再让后面去炸 SQL。

    两条检查的顺序与理由和 `tests/test_migrations.py::_assert_database_is_at_head`
    一样：一个没升上去的库会同时缺索引，先报"版本不对"就省得人去查索引。
    """
    head = migration_head()
    revision, has_fulltext = read_schema_state(engine)
    name = settings.EVAL_MYSQL_DATABASE
    if revision != head:
        raise EvalBackendError(
            f"评测库 {name!r} 的迁移版本是 {revision!r}，代码里的 head 是 {head!r}。"
            f"先建结构：MYSQL_DATABASE={name} alembic upgrade head"
            f"（PowerShell：$env:MYSQL_DATABASE='{name}'; alembic upgrade head）"
        )
    if not has_fulltext:
        raise EvalBackendError(
            f"评测库 {name!r} 缺 {FULLTEXT_INDEX}（FULLTEXT ngram）。"
            "这张索引只由迁移创建，所以看到这条基本就是"
            f"`MYSQL_DATABASE={name} alembic upgrade head` 没跑过。"
        )


def _require_backend_dialect(engine, backend: str) -> None:
    """参数要的后端必须和**连上的方言**一致，不一致就报错。

    这是"口径不可伪造"的根：`engine.keyword_path` 敢写 MySQL 全文检索，
    依据只能是连接实测出来的方言，不能是命令行上那个参数。
    """
    actual = engine.dialect.name
    if actual != backend:
        raise EvalBackendError(
            f"backend={backend!r}，但连上的方言是 {actual!r}。"
            "评测的口径字段由连接决定，不接受参数说了算。"
        )


def build_session_factory(backend: str | None = None):
    """评测用的 session 工厂。

    `sqlite`（默认）：独立的内存库 —— 不碰开发库，也不碰 `tests/conftest.py` 那个测试库。
    `mysql`：连 `EVAL_MYSQL_DATABASE` 那个**独立 schema**，结构由迁移负责（这里绝不
    `create_all`，否则建出来的表没有全文索引）。

    默认是 SQLite 而不是 MySQL：Tier 1a 的价值就在"零外部依赖，clone 下来就能跑"，
    把默认换成需要装库跑迁移，等于让每个人第一次运行都先报错。
    """
    backend = backend or EVAL_SQLITE

    if backend == EVAL_SQLITE:
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=engine)
        return sessionmaker(bind=engine, autoflush=False, autocommit=False)

    if backend == EVAL_MYSQL:
        engine = build_mysql_engine()
        _require_backend_dialect(engine, backend)
        check_eval_schema(engine)
        return sessionmaker(bind=engine, autoflush=False, autocommit=False)

    raise EvalBackendError(
        f"未知的评测后端 {backend!r}，可选：{' / '.join(BACKENDS)}"
    )


def _delete_ids(db: Session, model, column, ids: list[int]) -> int:
    """按主键列表删；空列表直接返回 0。

    不传空列表进 `IN ()`：MySQL 会把它编成 `IN (NULL)`（永远不命中，行为没错但很怪），
    而"这一轮什么都没删"在集成测试里恰恰是最需要区分的两种情况之一。
    """
    if not ids:
        return 0
    return db.execute(sa_delete(model).where(column.in_(ids))).rowcount or 0


def purge_eval_rows(session_factory) -> dict[str, int]:
    """删掉**评测账号名下**的行，返回各类条数。

    🔴 按账号往下删，不是整表 DELETE。本机 MySQL 里还有二十几个别的项目的库，
    业务 schema 的 `documents` 里有真实数据；"跑一次评测把旁边的表清了"这个事故
    在 2026-10-14 真发生过，这条纪律是拿它换来的。

    删除顺序 = 外键反序：chunks → documents → knowledge_bases → users → roles。

    为什么 `ingest` 之前也要调一次：`roles.code` / `users.username` /
    `knowledge_bases.name` 都是 unique，而上一轮如果崩在中途（Ctrl-C、断电）就不会
    走到收尾的清理 —— 这一轮的 `ingest` 会撞 IntegrityError，报错长得像"评测坏了"，
    真因只是上一轮的垃圾还在。
    """
    with session_factory() as db:
        user_ids = list(db.scalars(
            select(User.id).where(User.username == EVAL_USERNAME)
        ))
        role_ids = list(db.scalars(
            select(User.role_id).where(User.id.in_(user_ids))
        )) if user_ids else []
        kb_ids = list(db.scalars(
            select(KnowledgeBase.id).where(KnowledgeBase.owner_id.in_(user_ids))
        )) if user_ids else []
        doc_ids = list(db.scalars(
            select(Document.id).where(Document.knowledge_base_id.in_(kb_ids))
        )) if kb_ids else []

        counts = {
            "chunks": _delete_ids(db, DocumentChunk, DocumentChunk.document_id, doc_ids),
            "documents": _delete_ids(db, Document, Document.id, doc_ids),
            "knowledge_bases": _delete_ids(
                db, KnowledgeBase, KnowledgeBase.id, kb_ids
            ),
            "users": _delete_ids(db, User, User.id, user_ids),
        }
        # 角色只在**没有别人在用**的时候删：业务账号可能正挂着同一个 code='admin'
        live = set(db.scalars(select(User.role_id))) if role_ids else set()
        counts["roles"] = _delete_ids(
            db, Role, Role.id, [r for r in role_ids if r not in live]
        )
        db.commit()
    return counts


@contextmanager
def eval_database(backend: str | None, s: dataset.Suite):
    """一次评测运行的库生命周期：连库 → 清残留 → 灌语料 → 交出去 → 收尾清理。

    SQLite 那一路其实不需要清理（进程一结束内存就没了），但还是走同一条代码：
    分开写的话，只有 MySQL 那条分支的清理逻辑有人跑，它会在没人注意时烂掉。

    `s` 是必填的：灌哪套语料、打哪套时效标记由它决定。**没有默认套件** ——
    一旦有，"新套件被静默跳过"就回来了（spec 决策 D）。
    """
    factory = build_session_factory(backend)
    purge_eval_rows(factory)
    ingest(factory, s)
    try:
        yield factory
    finally:
        purge_eval_rows(factory)


def ingest(session_factory, s: dataset.Suite) -> dict[str, int]:
    """把套件的语料灌成"一个库 + 若干文档 + 切块"，并打上时效标记。

    切块走真实的 `splitter.split_text`，标记走真实的 `document_repository`
    —— 换掉这两处，评测量的就不是产品行为而是本文件自己写的简化版。

    时效设定（`superseded_by` / `retired`）从 `s` 取，本模块不再有它们的常量副本：
    原先这里是唯一读者、注册表是第二副本，那种形状下"只加注册表"会让泄漏门禁
    被静默稀释（`dataset.py` 注册表上方那段就是这个事故的理由）。
    """
    with session_factory() as db:
        role = Role(code="admin", name="管理员", description="评测用")
        db.add(role)
        db.flush()
        admin = User(
            username=EVAL_USERNAME, email=f"{EVAL_USERNAME}@local",
            password_hash=hash_password("eval-only"), role_id=role.id,
        )
        db.add(admin)
        db.flush()
        kb = KnowledgeBase(name=EVAL_KB_NAME, owner_id=admin.id, is_public=True)
        db.add(kb)
        db.flush()
        kb_id = kb.id

        doc_ids: dict[str, int] = {}
        for path in s.corpus_files():
            text = path.read_text(encoding="utf-8")
            doc = document_repository.create(
                db,
                knowledge_base_id=kb_id, uploader_id=admin.id,
                filename=path.name, stored_name=path.name,
                file_path=f"/evaluation/{path.name}", file_type=path.suffix.lstrip("."),
                file_size=len(text.encode("utf-8")),
            )
            pieces = splitter.split_text(
                text, settings.CHUNK_SIZE, settings.CHUNK_OVERLAP
            )
            document_chunk_repository.bulk_create(
                db, doc.id, [(i, None, p) for i, p in enumerate(pieces)]
            )
            doc.status = STATUS_COMPLETED
            doc.chunk_count = len(pieces)
            doc.char_count = sum(len(p) for p in pieces)
            doc_ids[path.stem] = doc.id

        # 时效标记放在全部文档建好之后：取代关系要两边都在表里才指得对
        for old, new in s.superseded_by.items():
            document_repository.mark_superseded(
                db, old_id=doc_ids[old], by_id=doc_ids[new]
            )
        for name, when in s.retired.items():
            document_repository.mark_retired(db, document_id=doc_ids[name], when=when)

        db.commit()
        return doc_ids


def _retrieve(db: Session, user: User, query: str, k: int) -> list[dict]:
    """走 `vector_service.search`，只把这台机器上没有的那一路替掉。

    替身范围刻意缩到最小：`embed_query` 与 `vector_store.search`（返回空向量路）。
    关键词路、RRF 融合、`_hydrate` 的权限与时效复核、重排开关判断 —— 全是真的。
    所以 Tier 1a 的数字要读成"**关键词路的** recall@k"，不是"混合检索的 recall@k"。
    """
    with (
        patch.object(embedding, "embed_query", lambda q: [0.0] * settings.EMBEDDING_DIM),
        patch.object(vector_store, "search", lambda vec, scope, limit: []),
    ):
        out = vector_service.search(db, user, query, top_k=k, rerank=False)
    return out["results"]


def _group_metrics(subset: list[dict], retrieved: dict, k: int, s: dataset.Suite) -> dict:
    """一组用例的指标 —— **同一批检索结果**，只换子集，一次检索都不许多。

    `recall_at_1` 不是新指标：`metrics.evaluate` 干的事就是把每条结果截到前 k 名
    再找 quote，所以"前 1 名里有没有命中"就是把 k 换成 1 再判一遍。Tier 1b 的
    `recall_by_k` 用的是同一个办法，两处口径必须同源，否则 @1 在两张表里不是同一个数。
    （`k=1` 那一次调用不算泄漏：`metrics.evaluate` 的泄漏计数不看 k，两个 k 给的是同一个数，
      门禁读的是档顶层那一个，见 `report._leak_verdict`。）

    为什么报告读 @1 而不是 @5：manufacturing 139 块、k=5 只覆盖 3.6%，
    而两套件的 recall@5 都是 1.0000 —— @5 在这一档没有鉴别力，
    "干扰项值多少分"只能在 @1 上看（Task 10-11 实测：@5 全满分、@1 0.4231）。

    空子集**不在这里短路**：`metrics.evaluate([])` 自己给 None（`metrics.py` 开头的
    "分母为 0 → None，不是 0.0"），报告据此写"不适用"而不是 0.0000。
    """
    at_k = metrics.evaluate(subset, retrieved, k=k, non_current_docs=s.non_current_docs)
    at_1 = metrics.evaluate(subset, retrieved, k=1)
    return {
        "n": len(subset),
        "recall_at_1": at_1["recall_at_k"],
        "recall_at_k": at_k["recall_at_k"],
        "mrr": at_k["mrr"],
        "samples": at_k["samples"],
        "retired_leak_count": at_k["retired_leak_count"],
    }


def run_tier1a(s: dataset.Suite, k: int = 5, backend: str | None = None) -> dict:
    """跑 Tier 1a，返回 `metrics.evaluate` 的结果（外加几行自报家门）。

    默认 SQLite —— 这一档的价值就是"零外部依赖，clone 下来就能跑"。
    `backend="mysql"` 时关键词路换成生产的全文检索分支，而且**照样不需要 Milvus、
    不需要 key**：它是"真 MySQL 上的数字"最便宜的一条路。

    结果里带 `suite`：一份报告可以并排放好几个套件的数字，而"这个 1.0 是哪套语料的"
    没有这行就没人答得出来 —— 数字脱离了语料就没有口径。

    结果里还带 `groups`（hard / normal 两组的 recall@1、@k、MRR、样本数）。
    🔴 这个键是整份计划里"干扰项值多少分"那个数的唯一来源，而计划本身没有把
    `difficulty.split_groups` 接到测得结果上的那一步（Task 13 只建函数、
    Task 7 只让渲染层"结果里有就转录"）—— 不接的后果不是红，是那一格永远写"未测"。
    接在这里而不是接在 report 里，是因为**这里已经有 `retrieved`**：
    分组必须复用同一批检索结果（零额外成本），而渲染层根本没有、也不该再去检索一次。
    """
    cases = list(s.cases())
    with eval_database(backend, s) as factory:
        with factory() as db:
            user = db.scalar(select(User).where(User.username == EVAL_USERNAME))
            assert user is not None, "ingest 没建出评测账号"
            retrieved = {c["id"]: _retrieve(db, user, c["question"], k) for c in cases}
        engine = factory.kw["bind"]
        dialect = engine.dialect.name

    result = metrics.evaluate(
        cases, retrieved, k=k, non_current_docs=s.non_current_docs
    )
    result["tier"] = "1a"
    result["suite"] = s.name
    result["engine"] = {
        "backend": dialect,
        "database": _db_label(engine),
        "keyword_path": keyword_path_label(dialect),
        # 这一档的向量路是替身。不写清楚，1.0 就会被当成"混合检索的成绩"读。
        "vector_path": "stub（本档只量关键词路）",
    }
    result["corpus_docs"] = len(s.corpus_names())
    hard, normal = difficulty.split_groups(s)
    result["groups"] = {
        "hard": _group_metrics(hard, retrieved, k, s),
        "normal": _group_metrics(normal, retrieved, k, s),
    }
    return result


# ==================== Tier 1b：真向量路 ====================

# 集合名不再有本模块的常量（Task 3 删掉了 `EVAL_COLLECTION`）：唯一来源是注册表里
# 每个套件的 `Suite.milvus_collection`，由调用方逐套件传进来。**不能**和生产集合同名
# 的理由跟着名字一起住在注册表上方（评测 chunk_id 从评测库自己发、从 1 开始，
# 生产集合里 id=1 属于某份真实文档 —— `upsert` 按主键覆盖，同名等于"跑一次评测
# 悄悄改掉一批生产向量"）。

# 四臂：走没走关键词路 × 重排开没开。
# 少了任何一臂，"混合检索"和"精排"这两条主张就各有一半没人量过。
ARMS = (
    ("vector", False, False),
    ("vector+rerank", False, True),
    ("hybrid", True, False),
    ("hybrid+rerank", True, True),
)
PRIMARY_ARM = "hybrid+rerank"      # 生产配置：报告与门禁都盯这一臂


@contextmanager
def _eval_collection(collection: str):
    """临时把 Milvus 集合名换成参数里那个评测集合（vector_store 全部函数都读这个配置）。

    名字由调用方从注册表取（`Suite.milvus_collection`）传进来：这层 patch 只影响
    "这台机器上这次运行"，出了 `with` 就还原，配置的本来值（生产集合）从头到尾
    没被当成评测目标读过。参数不许有默认值，更不许在这里回落到
    `settings.MILVUS_COLLECTION` —— 这条由
    `tests/test_eval_suites.py::test_the_collection_parameter_never_gets_a_default`
    真的守着（一句话写在 docstring 里而没有任何用例能让它红，那只是约定）。
    """
    with patch.object(settings, "MILVUS_COLLECTION", collection):
        yield


def reset_eval_collection(collection: str) -> int:
    """把套件对应的评测集合**清空**（按主键删行，不删集合），返回删除统计里的条数。

    为什么不是 `delete_by_kb(本轮 kb)`（2026-10-19 真事故）：第一次跑 `--mysql` 时
    日志刷了一片"检索命中孤儿向量"。集合里留的是**上一轮**的向量，而那一轮的 `kb_id`
    和这一轮不同 —— 真 MySQL 的自增 id 会跨过 DELETE 继续涨（前面几轮真库用例已经把
    `knowledge_bases` 推到 id=6、chunk 推到 121~144），于是 `delete_by_kb(6)` 一条都没
    删到，chunk 1~24 那批旧向量全部变成孤儿：命中之后回库取不到正文、被 `_hydrate` 丢掉，
    但**它们照样占 top_k 名额**。数字看着仍然正常（0.89 这种），只是被压低了没人知道。
    内存 SQLite 后端从来没暴露这一点：那里每轮的 kb/chunk 自增都从 1 开始，
    "只删当前 kb"恰好等价于清空 —— 一个靠实现细节成立的隐含假设。

    为什么不是 drop + 重建：真库实测，同一个客户端**先写过**这个集合再 drop/create，
    之后的 upsert 会落到那个已被丢掉的 collection id 上 —— 服务端不报错、`upsert`
    照报 24 条，按名字查回来是 0 条。删集合改的是"名字 → id"的映射，清空只改行，
    后者没这个坑。

    名字一律用参数、**不读配置**：参数由调用方从注册表取（`Suite.milvus_collection`，
    注册表里写死的字面量），读配置的话，一次"把参数换成 `settings.MILVUS_COLLECTION`"
    的"重构"就会清空生产向量。那条风险有专门用例守着 —— 断的是 `clear_collection`
    的调用记录，不是返回值。加套件时**必须**同时给集合名：两个套件共用一个集合，
    上一套件的向量就成了这一套件的孤儿（本函数 docstring 开头那段事故的另一半），
    `test_collection_names_are_distinct_across_suites` 会拦住重复。
    """
    with _eval_collection(collection):
        vector_store.ensure_collection()      # 存在 + 已 load，幂等
    return vector_store.clear_collection(collection)


def embed_corpus(session_factory, collection: str) -> int:
    """用真 bge-m3 把评测 chunk 灌进套件对应的评测集合，返回写入条数。

    先清集合再写（理由见 `reset_eval_collection`）：上一轮的向量留在里面，
    就会变成占名额的孤儿，把 recall 拉低成"看起来检索变差了"。
    """
    with session_factory() as db:
        rows = list(db.execute(
            select(DocumentChunk, Document.knowledge_base_id)
            .join(Document, Document.id == DocumentChunk.document_id)
            .where(Document.status == STATUS_COMPLETED)
            .order_by(DocumentChunk.id)
        ))
    if not rows:
        return 0

    vectors = embedding.embed_texts([chunk.content for chunk, _kb in rows])
    to_write = [
        ChunkVector(
            chunk_id=chunk.id,
            document_id=chunk.document_id,
            knowledge_base_id=kb_id,
            page_number=chunk.page_number,
            vector=vec,
        )
        for (chunk, kb_id), vec in zip(rows, vectors)
    ]
    with _eval_collection(collection):
        reset_eval_collection(collection)
        written = vector_store.upsert(to_write)
        vector_store.flush()
    return written


def _retrieve_real(db: Session, user: User, query: str, k: int, hybrid: bool, rerank: bool):
    """走真实链路取结果，只切换"混合"和"重排"两个开关。

    `RAG_RERANK_ENABLED` 显式打开是必要的：`search()` 里实际重排的判据是
    `rerank and RAG_RERANK_ENABLED`，如果环境里它是 false，"开重排"那一臂会静默退化成
    "和不开一模一样" —— 两臂数字相等，然后有人会说"重排没有收益"。
    """
    with (
        patch.object(settings, "RAG_HYBRID_ENABLED", hybrid),
        patch.object(settings, "RAG_RERANK_ENABLED", True),
    ):
        out = vector_service.search(db, user, query, top_k=k, rerank=rerank)
    return out["results"], out


def _skipped(reason: str, s: dataset.Suite) -> dict:
    """没 key / 没 Milvus 时的返回：**skipped + 指标 None**，不是 0。

    给 0 会让"没测"在报告里长得像"检索很差"，而门禁会因为一个 0 去拦一次没发生的评测。

    `suite` 也要带上（Task 4）：跨套件表在"这一档没跑"的情况下仍然要说得出是哪一套没跑，
    否则报告只能写成"有一档没跑" —— 形状与真跑一致，报告侧不用分两种情况读字段。
    """
    return {
        "tier": "1b", "suite": s.name, "skipped": reason, "engine": None, "arms": {},
        "recall_at_k": None, "mrr": None, "per_category": {}, "samples": {},
        "retired_leak_count": None, "retired_leaks": [], "misses": [],
    }


def run_tier1b(s: dataset.Suite, k: int = 5, backend: str | None = None) -> dict:
    """跑**这一个套件**的 Tier 1b 四臂，返回主臂指标 + `arms` 里全部四组。

    `backend="mysql"` 时混合那两臂的关键词路走的是全文检索分支（生产同一条）；
    默认 SQLite 走 LIKE。**`engine.keyword_path` 由连接实测的方言决定**，
    不接受参数说了算 —— 见 `_require_backend_dialect`。

    `s` 是必填的：语料、用例、时效判定、Milvus 集合名全都由它给出。签名里留默认值
    就等于把"新套件静默不跑"重新请回来（spec 决策 D），而这一档比 Tier 1a 更危险：
    集合名也跟着套件走，回落成默认的那一套会去清空另一个套件的向量。
    """
    if not settings.EMBEDDING_API_KEY:
        return _skipped("未配置 EMBEDDING_API_KEY —— 造不出向量，Tier 1b 全部未测", s)

    from app.core.exceptions import AppException

    with eval_database(backend, s) as factory:
        try:
            written = embed_corpus(factory, s.milvus_collection)
        except AppException as exc:
            return _skipped(f"Milvus / embedding 不可达：{exc.message}", s)
        if not written:
            return _skipped("一条向量都没写进去（语料没切块？），Tier 1b 全部未测", s)

        cases = list(s.cases())
        arms: dict[str, dict] = {}
        # 🔴 取结果也必须套在 `_eval_collection(s.milvus_collection)` 里。只在写入时切换的话，
        # 四臂查的是生产集合（评测向量根本没写进去），`vector` 臂 recall 会全 0，
        # 而 hybrid 臂靠关键词路照样拿满分 —— 于是"向量路没用"这个假结论就诞生了。
        # 读路径用的必须是**同一个**套件名下的集合：写和读各查各的集合，
        # 数字会变成"向量臂全 0"，而原因只是两侧名字不一致，不是检索不行。
        #
        # 🔴 整段测量包在 try 里：上游（embedding / 重排）在**测量中途**失败时，
        # 必须只让本档变成 skipped。2026-10-27 就是这里炸穿的 —— 一次 read timeout
        # 把 Tier 1a 的数字、报告文件、门禁退出码一起带走了，等于一个外部依赖抖动
        # 让另一档的结论也没了结论。半个 arms 也不许拿去算平均：四臂数量不齐时，
        # "重排有没有收益"那个对比就悄悄换了基数，而这种数字最难看出来。
        try:
            with factory() as db, _eval_collection(s.milvus_collection):
                user = db.scalar(select(User).where(User.username == EVAL_USERNAME))
                for name, hybrid, rerank in ARMS:
                    retrieved = {}
                    reran_any = False
                    for case in cases:
                        results, out = _retrieve_real(
                            db, user, case["question"], k, hybrid, rerank
                        )
                        retrieved[case["id"]] = results
                        reran_any = reran_any or bool(out.get("reranked"))
                    result = metrics.evaluate(
                        cases, retrieved, k=k, non_current_docs=s.non_current_docs
                    )
                    # 同一批检索结果按不同名次深度再判一遍 —— 不额外花钱（结果已按名次排序，
                    # `evaluate` 只是截前 kk 名）。为什么必须带这个：24 个块的库里 k=5 等于
                    # 覆盖全库 21%，四臂 recall@5 全是 1.0 —— 一个不可能失败的测试不算度量。
                    # 有鉴别力的数是 recall@1。
                    result["recall_by_k"] = {
                        str(kk): metrics.evaluate(cases, retrieved, k=kk)["recall_at_k"]
                        for kk in (1, 3, k)
                    }
                    result["arm"] = name
                    # 这一臂到底有没有真的重排：只看开关会骗人（上游失败会自动降级）
                    result["rerank_actually_ran"] = reran_any
                    arms[name] = result
        except AppException as exc:
            return _skipped(f"测量中途上游失败，本档全部未测：{exc.message}", s)

        engine = factory.kw["bind"]
        dialect = engine.dialect.name

    primary = arms[PRIMARY_ARM]
    out = dict(primary)
    out.update({
        "tier": "1b",
        "suite": s.name,
        "skipped": None,
        "arms": arms,
        "engine": {
            "backend": dialect,
            "database": _db_label(engine),
            "vector_path": "real milvus",
            "keyword_path": keyword_path_label(dialect),
            "collection": s.milvus_collection,
            "embedding_model": settings.EMBEDDING_MODEL,
            "vectors_written": written,
            "rerank_model": settings.RERANK_MODEL,
        },
    })
    return out


if __name__ == "__main__":
    import sys

    chosen = EVAL_MYSQL if "--mysql" in sys.argv[1:] else EVAL_SQLITE
    # 遍历注册表，不在这里留 `suite("policy")` 字面量：这一条是给人手动复核用的入口，
    # 它默认只跑一套的话，"新套件没数字"和"新套件数字正常"在这台机器上长得一样。
    # `--suite <name>` 的过滤在 `report.py` 那一层（Task 6），这里保持最小。
    for suite_name, suite_obj in dataset.SUITES.items():
        print(f"=== 套件 {suite_name} ===")
        data = run_tier1a(suite_obj, backend=chosen)
        print(
            "Tier 1a [{e[backend]} / {e[keyword_path]}]  "
            "recall@{k}={recall_at_k}  MRR={mrr}  "
            "非现行泄漏={retired_leak_count}  "
            "样本(判命中/该拒答)={s[graded]}/{s[refusal]}".format(
                **data, s=data["samples"], e=data["engine"]
            )
        )
        for cat, v in data["per_category"].items():
            print(f"  {cat:<16} recall@5={v['recall_at_k']}  n={v['n']}")
        for m in data["misses"]:
            print(f"  MISS {m['id']} [{m['category']}] {m['question']} -> {m['top_docs']}")
