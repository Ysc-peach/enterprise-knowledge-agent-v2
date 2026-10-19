"""并发灌库不死锁 —— **真连 MySQL** 的集成测试。

默认跳过。要跑：

    PowerShell:  $env:RUN_MYSQL_INTEGRATION="1"; python -m pytest tests/test_ingest_concurrency_mysql.py -v

## 为什么 SQLite 测不出来、必须真库

`process_document` 的"先删后插"是同一个事务里的两条语句：

    DELETE FROM document_chunks WHERE document_id = :id   -- 没删到东西也要锁"这段区间没有行"
    INSERT INTO document_chunks (document_id, chunk_index, ...) VALUES ...

InnoDB 在 REPEATABLE READ 下给这条 DELETE 加的是**间隙锁**（实测锁在
`uq_doc_chunk_index` 的 supremum 记录上，`SHOW ENGINE INNODB STATUS` 里两条事务
都是 `lock_mode X ... supremum`）。新的 document_id 只会往右长，所以**每一份新文档
的 chunk 都插在同一段间隙里**。两个并发任务各持有对方需要的间隙锁，各自又要在
这段间隙里插入（insert intention 与 gap lock 互斥）→ 环 → 1213。

SQLite 没有间隙锁，所以 464 条默认测试全绿也挡不住它。这不是理论推演：
2026-10-19 在真 MySQL 上并发灌 4 份文档，**4 次里死 3 次**（16 份中 13 份失败）。

## 它盯的到底是什么

不盯"有没有死锁日志"，盯**用户可见的结果**：每份文档都要走到 completed。
死锁一旦回来，一定有文档停在 processing/failed。

数据安全沿用 `test_mysql_hybrid.py` 的纪律：只用高位 id 段（9000001xx 起）、
`SET FOREIGN_KEY_CHECKS=0` 只为造父行、teardown 显式删干净。
"""

import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.db import session as db_session
from app.models.document import STATUS_PENDING, Document
from app.models.document_chunk import DocumentChunk
from app.services import document_service

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_MYSQL_INTEGRATION") != "1",
    reason="需要真实 MySQL：设 RUN_MYSQL_INTEGRATION=1 才跑",
)

BASE_ID = 900000100
KB_ID = 900000900
USER_ID = 900000901
CONCURRENCY = 5


def _doc_text(i: int) -> str:
    return f"# 并发灌库测试 {i}\n\n" + ("这是一段会被切成多块的中文正文，用来制造多条 chunk。" * 30) + f"\n编号 {i}\n"


@pytest.fixture()
def mysql_docs(tmp_path, monkeypatch):
    """造 CONCURRENCY 份 pending 文档 + 落盘文件，并把后台任务的 session 换到真库。"""
    engine = create_engine(settings.mysql_url)
    Session = sessionmaker(bind=engine)
    monkeypatch.setattr(db_session, "new_session", Session)
    # Milvus 清理与"MySQL 上的锁"无关；留真调用会让这条测试同时依赖 Milvus 起着。
    monkeypatch.setattr(document_service, "_purge_vectors", lambda _document_id: None)

    doc_ids = []
    setup = Session()
    try:
        setup.execute(text("SET FOREIGN_KEY_CHECKS=0"))
        for i in range(CONCURRENCY):
            f = tmp_path / f"{uuid.uuid4().hex}.md"
            f.write_text(_doc_text(i), encoding="utf-8")
            doc = Document(
                id=BASE_ID + i,
                knowledge_base_id=KB_ID,
                uploader_id=USER_ID,
                filename=f"concurrent-{i}.md",
                stored_name=f.name,
                file_path=str(f),
                file_type="md",
                file_size=f.stat().st_size,
                status=STATUS_PENDING,
            )
            setup.add(doc)
            setup.flush()
            doc_ids.append(doc.id)
        setup.commit()
    finally:
        setup.close()

    yield doc_ids

    cleanup = Session()
    try:
        cleanup.execute(text("SET FOREIGN_KEY_CHECKS=0"))
        cleanup.execute(text(
            "DELETE FROM document_chunks WHERE document_id BETWEEN :a AND :b"),
            {"a": BASE_ID, "b": BASE_ID + CONCURRENCY - 1})
        cleanup.execute(text(
            "DELETE FROM documents WHERE id BETWEEN :a AND :b"),
            {"a": BASE_ID, "b": BASE_ID + CONCURRENCY - 1})
        cleanup.commit()
    finally:
        cleanup.close()
        engine.dispose()


def test_concurrent_ingest_all_complete(mysql_docs):
    """并发 process_document 必须每份都走到 completed。

    死锁回来时先看到的是"漏出异常"（后台任务本该吃掉一切），
    然后是 status 停在 processing —— 两条都断言，少一条都可能让回归只看得到一半。
    """
    doc_ids = mysql_docs
    gate = threading.Barrier(CONCURRENCY)
    leaked = []

    def run(doc_id: int) -> None:
        gate.wait()  # 让 5 个任务尽量同时进入"先删后插"
        try:
            document_service.process_document(doc_id)
        except BaseException as exc:  # noqa: BLE001 —— 后台任务抛出来就是缺陷
            leaked.append((doc_id, type(exc).__name__, str(exc)[:200]))

    with ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
        list(pool.map(run, doc_ids))

    engine = create_engine(settings.mysql_url)
    Session = sessionmaker(bind=engine)
    with Session() as db:
        rows = db.execute(
            select(Document).where(Document.id.in_(doc_ids))
        ).scalars().all()
        state = {d.id: (d.status, d.chunk_count) for d in rows}
        chunk_rows = db.execute(
            select(DocumentChunk).where(DocumentChunk.document_id.in_(doc_ids))
        ).scalars().all()
    engine.dispose()

    assert not leaked, f"异常漏出后台任务：{leaked}"
    not_done = {k: v for k, v in state.items() if v[0] != "completed"}
    assert not not_done, (
        f"{len(not_done)}/{CONCURRENCY} 份没走到 completed —— 并发 ingest 里出现了锁冲突。"
        f"实际状态：{not_done}；已落库 chunk {len(chunk_rows)} 条"
    )
    # 每份文档都真的切了块，而不是"状态对了但内容没进去"
    assert all(cnt > 0 for _, cnt in state.values()), f"有文档 completed 却 0 块：{state}"
