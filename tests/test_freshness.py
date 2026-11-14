"""文档时效（现行 / 被取代 / 已废止）的判定与迁移。

为什么单独立一个文件：时效是这个系统里少数**错了不会报错、只会安静地给出过期答案**
的地方 —— 没有异常、没有日志，用户看到的是一条带着引用和文档名的、看起来完全可信的
错误回答。所以判定函数和迁移都得有用例钉住。
"""

from datetime import date, datetime

from sqlalchemy import inspect

from app.models.document import Document, is_current


def _doc(**kw) -> Document:
    """造一个不入库的 Document 实例，只用来喂 is_current()。"""
    return Document(**kw)


# ==================== 判定：现行 ≡ 两个指针都为空 ====================


def test_is_current_true_for_plain_document():
    assert is_current(_doc()) is True


def test_superseded_document_is_not_current():
    assert is_current(_doc(superseded_by_id=7)) is False


def test_retired_document_is_not_current():
    assert is_current(_doc(retired_at=datetime(2026, 1, 1))) is False


def test_effective_date_alone_does_not_change_currency():
    """生效日只是**凭证与展示**信息，不参与"现行"判定。

    否则一份写了未来生效日的文档会突然"不现行" —— 而它只是还没开始生效，
    不是被废止。两件事混在一个字段里，迟早有人拿它做过滤。
    """
    assert is_current(_doc(effective_date=date(2027, 1, 1))) is True


def test_none_is_not_current():
    """取不到文档行时按"不现行"处理 —— 宁可不引用，也不引用一份查不到的东西。"""
    assert is_current(None) is False


# ==================== 迁移：能加上、能撤销、不依赖真 MySQL ====================
#
# 现有的 drift 检查（tests/test_migrations.py）被 @requires_mysql 挡着，
# 所以"新迁移到底做了什么"在默认套件里其实没人验。下面三条补的就是这一格。
#
# 做法是拿**真实的 alembic 执行路径**跑：把连接串临时指到一个 SQLite 文件，
# 先 `stamp` 到上一版，再 `upgrade head`。这样连 `down_revision` 有没有挂错
# 都会一起暴露 —— 手工 import 迁移文件去调 upgrade() 反而验不到这些。

_PREVIOUS_REVISION = "d9e4f1a2b3c5"   # 时效迁移之前那个 head（FULLTEXT ngram 那条）
_THIS_REVISION = "a7f1c93d5b28"       # 时效迁移自己

_NEW_COLUMNS = {"effective_date", "version_tag", "superseded_by_id", "retired_at"}

# 时效字段之前 documents 长什么样（列取自 models/document.py 的既有定义）。
# 刻意用裸 DDL 而不是 Base.metadata.create_all —— 后者会把**新列**一起建出来，
# 那"迁移到底加了什么"这条检查就变成空转了。
_DOCUMENTS_BEFORE = """
CREATE TABLE documents (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    knowledge_base_id INTEGER NOT NULL,
    uploader_id INTEGER NOT NULL,
    filename VARCHAR(255) NOT NULL,
    stored_name VARCHAR(255) NOT NULL,
    file_path VARCHAR(512) NOT NULL,
    file_type VARCHAR(16) NOT NULL,
    file_size BIGINT NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'pending',
    chunk_count INTEGER NOT NULL DEFAULT 0,
    char_count INTEGER NOT NULL DEFAULT 0,
    error_msg TEXT,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
)
"""


def _alembic_config():
    """不带 ini 的 Config。

    不传 alembic.ini 是有原因的：env.py 会对 config_file_name 调 fileConfig()，
    那会把 pytest 的日志捕获整个换掉。script_location 自己指过去就够了。
    """
    from pathlib import Path

    from alembic.config import Config

    root = Path(__file__).resolve().parents[1]
    cfg = Config()
    cfg.set_main_option("script_location", str(root / "migrations"))
    return cfg


def _migrate_to_freshness(tmp_path, monkeypatch):
    """建一张"时效之前"的 documents，然后让 alembic 把它升到**时效那一版**。返回 engine。

    ⚠️ 目标不是 `head`：这个临时库里只有 documents 一张表，而 head 会随后续迁移前移
    （例如 conversations 的摘要覆盖面列）。写 head 等于让本文件被任何一条无关的新迁移
    连带挂掉 —— 它要验的只有时效这一条，所以目标写死成它自己的 revision。
    """
    from alembic import command
    from sqlalchemy import create_engine

    from app.config import Settings

    url = f"sqlite:///{tmp_path / 'mig.db'}"
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.exec_driver_sql(_DOCUMENTS_BEFORE)
    engine.dispose()

    monkeypatch.setattr(Settings, "mysql_url", property(lambda self: url))

    cfg = _alembic_config()
    command.stamp(cfg, _PREVIOUS_REVISION)
    command.upgrade(cfg, _THIS_REVISION)
    return create_engine(url)


def test_migration_adds_the_four_columns_and_the_index(tmp_path, monkeypatch):
    engine = _migrate_to_freshness(tmp_path, monkeypatch)
    with engine.connect() as conn:
        cols = {c["name"] for c in inspect(conn).get_columns("documents")}
        indexes = {r[1] for r in conn.exec_driver_sql("PRAGMA index_list('documents')")}
    engine.dispose()

    assert _NEW_COLUMNS <= cols, f"迁移没把列加齐，缺 {_NEW_COLUMNS - cols}"
    assert "ix_documents_superseded_by_id" in indexes, (
        "缺索引：按 superseded_by_id 反查取代关系会全表扫"
    )


def test_migration_downgrade_removes_everything_it_added(tmp_path, monkeypatch):
    """downgrade 必须能干净回退 —— 迁移不可逆等于没有 downgrade。"""
    from alembic import command

    engine = _migrate_to_freshness(tmp_path, monkeypatch)
    command.downgrade(_alembic_config(), _PREVIOUS_REVISION)
    with engine.connect() as conn:
        cols = {c["name"] for c in inspect(conn).get_columns("documents")}
    engine.dispose()

    assert not (_NEW_COLUMNS & cols), f"downgrade 没删干净：{_NEW_COLUMNS & cols}"


def test_new_columns_are_nullable_so_existing_rows_survive(tmp_path, monkeypatch):
    """老数据不需要回填：四个列都可空，NULL 即"现行"。

    这条钉的是一个很容易做反的决定 —— 一旦给它们 NOT NULL 或默认值语义，
    升级就会要求回填历史数据，而回填脚本迟早和 is_current() 的口径不一致。
    """
    engine = _migrate_to_freshness(tmp_path, monkeypatch)
    with engine.connect() as conn:
        meta = {c["name"]: c for c in inspect(conn).get_columns("documents")}
    engine.dispose()

    for name in _NEW_COLUMNS:
        assert meta[name]["nullable"] is True, f"{name} 不该是 NOT NULL"


# ==================== 两个形态不许漂移 ====================


def test_sql_condition_agrees_with_is_current(session_factory):
    """SQL 谓词与 Python 判定必须圈出同一批文档。

    同一个规则现在有两个形态（在库里挡一次、回库之后再判一次）。两处手写迟早漂移，
    而漂移的后果是"某条路径漏过滤却没人发现"—— 这条用例就是钉"不许漂"的。
    """
    from datetime import date, datetime

    from sqlalchemy import select

    from app.models import KnowledgeBase
    from app.models.document import Document, current_document_condition, is_current

    def _doc(**kw):
        base = dict(
            knowledge_base_id=1, uploader_id=1, filename="f.txt", stored_name="s.txt",
            file_path="/tmp/s.txt", file_type="txt", file_size=1,
        )
        base.update(kw)
        return Document(**base)

    with session_factory() as db:
        kb = KnowledgeBase(name="钉一致性", owner_id=1, is_public=True)
        db.add(kb)
        db.flush()
        docs = [
            _doc(knowledge_base_id=kb.id),                                    # 现行
            _doc(knowledge_base_id=kb.id, superseded_by_id=99),               # 被取代
            _doc(knowledge_base_id=kb.id, retired_at=datetime(2026, 1, 1)),   # 已废止
            _doc(knowledge_base_id=kb.id, effective_date=date(2027, 1, 1)),   # 未来生效，仍现行
        ]
        db.add_all(docs)
        db.flush()

        expected = {d.id for d in docs if is_current(d)}
        actual = set(
            db.scalars(select(Document.id).where(current_document_condition())).all()
        )

    assert actual == expected, (
        f"is_current() 与 SQL 谓词结果不一致：只在一边出现的是 "
        f"{(actual - expected) | (expected - actual)}"
    )
