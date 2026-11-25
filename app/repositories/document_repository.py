"""文档数据访问。只负责查/写数据库，不做权限判断。"""

from datetime import date, datetime

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models.document import (
    STATUS_COMPLETED,
    STATUS_FAILED,
    Document,
    current_document_condition,
)


def get_by_id(db: Session, document_id: int) -> Document | None:
    return db.get(Document, document_id)


def list_by_kb(
    db: Session, kb_id: int, *, limit: int | None = None, offset: int = 0
) -> list[Document]:
    stmt = (
        select(Document)
        .where(Document.knowledge_base_id == kb_id)
        .order_by(Document.id.desc())
    )
    if offset:
        stmt = stmt.offset(offset)
    if limit is not None:
        stmt = stmt.limit(limit)
    return list(db.scalars(stmt))


def list_all(
    db: Session, *, limit: int | None = None, offset: int = 0
) -> list[Document]:
    """仅系统管理员路径使用（他要看的是全部，不受知识库授权限制）。"""
    stmt = select(Document).order_by(Document.id.desc())
    if offset:
        stmt = stmt.offset(offset)
    if limit is not None:
        stmt = stmt.limit(limit)
    return list(db.scalars(stmt))


def get_by_ids(db: Session, document_ids: list[int]) -> list[Document]:
    """按 id 批量取（检索结果要显示文件名，用它一次取完，避免 N+1）。"""
    if not document_ids:
        return []
    return list(db.scalars(select(Document).where(Document.id.in_(document_ids))))


def list_by_kb_ids(
    db: Session, kb_ids: list[int], *, limit: int | None = None, offset: int = 0
) -> list[Document]:
    """按知识库 id 列表查（空列表直接返回，避免生成 IN () 这种非法 SQL）。"""
    if not kb_ids:
        return []
    stmt = (
        select(Document)
        .where(Document.knowledge_base_id.in_(kb_ids))
        .order_by(Document.id.desc())
    )
    if offset:
        stmt = stmt.offset(offset)
    if limit is not None:
        stmt = stmt.limit(limit)
    return list(db.scalars(stmt))


def list_file_paths_by_kb(db: Session, kb_id: int) -> list[str]:
    """某个知识库下全部文档的磁盘路径。

    给"删知识库要连带清文件"用：必须在删 Document 行之前调，
    行删掉之后就再也查不出路径了。
    """
    stmt = select(Document.file_path).where(Document.knowledge_base_id == kb_id)
    return list(db.scalars(stmt))


def list_file_refs_by_kb(db: Session, kb_id: int) -> list[tuple[str, str | None]]:
    """返回某知识库下全部文档的 (file_path, storage_key)。"""
    stmt = select(Document.file_path, Document.storage_key).where(
        Document.knowledge_base_id == kb_id
    )
    return [(row[0], row[1]) for row in db.execute(stmt).all()]


def find_current_by_kb_and_hash(
    db: Session, kb_id: int, content_hash: str
) -> Document | None:
    """在同知识库内按 SHA256 查找现行文档（用于上传去重）。"""
    stmt = (
        select(Document)
        .where(Document.knowledge_base_id == kb_id)
        .where(Document.content_hash == content_hash)
        .where(current_document_condition())
        .order_by(Document.id.desc())
        .limit(1)
    )
    return db.scalar(stmt)


def stats_by_kb_ids(
    db: Session, kb_ids: list[int]
) -> dict[int, tuple[int, datetime | None]]:
    """批量聚合每个知识库的文档总数与最近更新时间（单条 GROUP BY SQL，零 N+1）。"""
    if not kb_ids:
        return {}
    stmt = (
        select(
            Document.knowledge_base_id,
            func.count(Document.id),
            func.max(Document.updated_at),
        )
        .where(Document.knowledge_base_id.in_(kb_ids))
        .group_by(Document.knowledge_base_id)
    )
    return {
        int(kb_id): (int(cnt), latest_at)
        for kb_id, cnt, latest_at in db.execute(stmt).all()
    }


def create(
    db: Session,
    *,
    knowledge_base_id: int,
    uploader_id: int,
    filename: str,
    stored_name: str,
    file_path: str,
    file_type: str,
    file_size: int,
    content_hash: str | None = None,
    storage_key: str | None = None,
    source_type: str = "upload",
    source_uri: str | None = None,
    version_tag: str | None = None,
    effective_date: date | None = None,
) -> Document:
    """只 flush 不 commit —— 事务边界归 Service 层（全项目统一约定）。"""
    doc = Document(
        knowledge_base_id=knowledge_base_id,
        uploader_id=uploader_id,
        filename=filename,
        stored_name=stored_name,
        file_path=file_path,
        file_type=file_type,
        file_size=file_size,
        content_hash=content_hash,
        storage_key=storage_key,
        source_type=source_type,
        source_uri=source_uri,
        version_tag=version_tag,
        effective_date=effective_date,
    )
    db.add(doc)
    db.flush()
    return doc


def mark_superseded(db: Session, *, old_id: int, by_id: int) -> Document:
    """把 `old` 标成"被 `by` 取代"。只 flush 不 commit（事务边界归 service）。

    三条拒绝都是**数据完整性**，不是业务规则：

      · 自引用 → 这份文档自己取代自己，从此永久不现行且没人能解释为什么；
      · 取代者不存在 → 造出悬空指针，后果和"删掉新版没清指针"完全一样
        （见 `delete()` 的说明）；`ondelete="SET NULL"` 只对真执行外键的引擎有效，
        所以不能指望数据库替我们兜这个。
      · 被标记的文档不存在 → 同上，写了一个没人能读回来的状态。

    抛 ValueError 而不是 AppException：这是调用方写错了代码，不是用户请求非法。
    """
    if old_id == by_id:
        raise ValueError("mark_superseded: 不能取代自己")
    successor = db.get(Document, by_id)
    if successor is None:
        raise ValueError(f"mark_superseded: 取代者 {by_id} 不存在，会留下悬空指针")
    doc = db.get(Document, old_id)
    if doc is None:
        raise ValueError(f"mark_superseded: 文档 {old_id} 不存在")

    doc.superseded_by_id = by_id
    db.flush()
    return doc


def mark_retired(db: Session, *, document_id: int, when: datetime) -> Document:
    """把文档标成已废止。`when` 由调用方给（不写 `now()`）——
    评测语料要构造"三年前就废止了"这种情形，取当前时间就没法测。
    """
    doc = db.get(Document, document_id)
    if doc is None:
        raise ValueError(f"mark_retired: 文档 {document_id} 不存在")

    doc.retired_at = when
    db.flush()
    return doc


def clear_retired(db: Session, *, document_id: int) -> Document:
    """恢复已废止文档为未废止状态（只 flush 不 commit）。"""
    doc = db.get(Document, document_id)
    if doc is None:
        raise ValueError(f"clear_retired: 文档 {document_id} 不存在")
    doc.retired_at = None
    db.flush()
    return doc


def delete(db: Session, doc: Document) -> None:
    """删除文档，chunk 由 ORM cascade 一起删。

    ⚠️ 还要**显式**把指向它的 `superseded_by_id` 清成 NULL。
    模型上写了 `ondelete="SET NULL"`，但那只在真执行外键的引擎上有效 ——
    测试库（SQLite）没开 `PRAGMA foreign_keys`，于是删掉新版会让旧版指针悬空，
    而 `is_current()` 见非空即判"不现行" → 那份旧版**永久隐身**，
    没有日志、没有计数，检索只是安静地少了一条。
    跨引擎行为必须一致，所以这里显式做；数据库约束退化为非 ORM 写入时的兜底。
    """
    db.execute(
        update(Document)
        .where(Document.superseded_by_id == doc.id)
        .values(superseded_by_id=None)
    )
    db.delete(doc)
    db.flush()


def list_unfinished(db: Session) -> list[Document]:
    """还没处理完的文档（pending / processing）。

    启动时用它兜底：进程中途被杀会留下永远停在 processing 的记录，
    没有这个查询就没人会发现它们。Phase 5 之后可接任务队列进一步处理。
    """
    stmt = select(Document).where(
        Document.status.notin_([STATUS_COMPLETED, STATUS_FAILED])
    )
    return list(db.scalars(stmt))
