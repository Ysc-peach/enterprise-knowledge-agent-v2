"""文档业务逻辑：上传 → 处理 → 查询 → 删除。

两条链路要分清：
  请求链路（upload_document / list / get / delete）：用接口层的 db session，
      请求结束就关闭，权限校验在这里做。
  处理链路（process_document）：跑在 BackgroundTasks 里，**请求早就结束了**，
      接口层那个 session 已经关闭，所以必须自己开一个 session。

权限口径全部复用 knowledge_service.ensure_kb_permission：
  上传 / 删除 → 需要对该知识库 write
  列表 / 详情 / chunk → 需要 read
write 档位在 Phase 3 就留好了（当时注释里写明是留给文档写入的），这里正式启用。
"""

import logging
from datetime import date, datetime, timezone
from pathlib import Path

from fastapi import BackgroundTasks, UploadFile
from sqlalchemy.orm import Session

from app.config import settings
from app.core.exceptions import AppException
from app.core.response import ErrorCode
from app.db import session as db_session
from app.ingestion.connectors import UploadConnector
from app.models.document import (
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_PROCESSING,
    VECTOR_STATUS_NONE,
    Document,
)
from app.models.document_chunk import DocumentChunk
from app.models.ingestion_job import IngestionJob
from app.models.user import User
from app.rag import cleaner, loader, splitter
from app.rag.chunkers import get_chunker
from app.repositories import (
    document_chunk_repository,
    document_parent_chunk_repository,
    document_repository,
)
from app.services import ingestion_service, knowledge_service
from app.utils import file_storage

logger = logging.getLogger(__name__)
_upload_connector = UploadConnector()

# 对外统一话术：区分"不存在"和"无权访问"等于把枚举能力还给攻击者
NO_ACCESS_MSG = "文档不存在或无权访问"


# ==================== 上传 ====================


async def upload_document(
    db: Session,
    user: User,
    kb_id: int,
    upload: UploadFile,
    *,
    version_tag: str | None = None,
    effective_date: date | None = None,
    supersede_document_id: int | None = None,
    force: bool = False,
) -> Document:
    """保存文件并建一条 pending 记录，支持 SHA256 同库去重与按版本取代旧文档。"""
    kb = knowledge_service.ensure_kb_permission(db, user, kb_id, knowledge_service.PERM_WRITE)

    old_doc: Document | None = None
    if supersede_document_id is not None:
        old_doc = document_repository.get_by_id(db, supersede_document_id)
        if old_doc is None or old_doc.knowledge_base_id != kb.id:
            raise AppException(ErrorCode.NOT_FOUND, "待取代的旧文档不存在或不属于该知识库")

    clean_version = version_tag.strip() if isinstance(version_tag, str) else None
    if clean_version == "":
        clean_version = None

    source_doc = await _upload_connector.from_upload(
        upload,
        knowledge_base_id=kb.id,
        version_tag=clean_version,
        effective_date=effective_date,
    )
    saved = source_doc.saved_file

    # 同知识库 SHA256 内容去重（force=True 时跳过，允许刻意保留副本）
    if not force:
        dup = document_repository.find_current_by_kb_and_hash(db, kb.id, saved.content_hash)
        if dup is not None:
            file_storage.delete_file(saved.file_path, storage_key=saved.storage_key)
            raise AppException(
                ErrorCode.CONFLICT,
                f"该知识库已存在内容完全相同的现行文档《{dup.filename}》(ID={dup.id})；"
                "如需强制重复上传请开启「强制上传」",
            )

    try:
        doc = document_repository.create(
            db,
            knowledge_base_id=kb.id,
            uploader_id=user.id,
            filename=source_doc.filename,
            stored_name=saved.stored_name,
            file_path=str(saved.file_path),
            file_type=saved.file_type,
            file_size=saved.file_size,
            content_hash=saved.content_hash,
            storage_key=saved.storage_key,
            source_type=source_doc.source_type,
            source_uri=source_doc.source_uri,
            version_tag=source_doc.version_tag,
            effective_date=source_doc.effective_date,
        )
        if old_doc is not None:
            document_repository.mark_superseded(db, old_id=old_doc.id, by_id=doc.id)
        db.commit()
    except Exception:
        # 记录没入库，落盘的文件就得清掉，否则会攒下一堆没人引用的垃圾文件
        db.rollback()
        file_storage.delete_file(saved.file_path, storage_key=saved.storage_key)
        raise

    logger.info(
        "上传文档 doc_id=%s kb_id=%s filename=%s size=%s sha256=%s supersede=%s by=%s",
        doc.id, kb.id, doc.filename, doc.file_size, saved.content_hash[:12],
        supersede_document_id, user.username,
    )
    return doc


# ==================== 处理（后台任务）====================


def _mark_failed(db: Session, document_id: int, message: str) -> None:
    """把文档标记为失败。

    ⚠️ 入参是 **id 而不是 ORM 对象**，而且第一件事是 `rollback()` 再按 id 重查。
    理由不是风格：走到这里的典型路径是"flush 失败"，那时 session 处于
    pending-rollback、对象属性又被更早的 commit 全部过期 —— 只要碰一下 `doc.id`，
    SQLAlchemy 就去惰性重查并抛 `PendingRollbackError`，于是"记录失败"这件事自己失败，
    文档永久停在 processing（2026-10-19 真 MySQL 并发灌库时 4 份死 3 份就是这个形状）。
    """
    db.rollback()
    doc = document_repository.get_by_id(db, document_id)
    if doc is None:
        # 文档已被删除（撤权/清理），没什么可标记的
        return
    doc.status = STATUS_FAILED
    doc.error_msg = message
    doc.chunk_count = 0
    db.commit()


def process_document(document_id: int) -> None:
    """解析 → 清洗 → 切分 → 入库。**必须在后台执行**，会自己开 session。

    设计要点：
    - session 统一走 `db_session.new_session()` —— 它就是一个**可替换点**
      （`app.db.session.new_session`），测试换那一处，后台任务就会写进 SQLite
      而不是真库。以前这里用的是模块级 `SessionLocal`，于是"要 patch 的地方"
      凭空多了一处（漏掉它的后果不是测试变红，而是**静默写真库**）。
    - 任何异常都不往外抛：后台任务的异常没人接，抛出去只会变成日志里一行 traceback，
      而文档会永远卡在 processing。这里全部吃掉并落到 status=failed + error_msg。
    """
    with db_session.new_session() as db:
        doc = document_repository.get_by_id(db, document_id)
        if doc is None:
            logger.warning("文档不存在，跳过处理 doc_id=%s", document_id)
            return

        doc.status = STATUS_PROCESSING
        doc.error_msg = None
        db.commit()

        try:
            with file_storage.open_document_local_path(doc.file_path, doc.storage_key) as local_path:
                loaded = loader.load(local_path, doc.file_type)
            # 转录来源要一路带到 chunk 上：引用展示得能说出"这段是模型读的，不是原文"。
            chunk_meta = ({"extracted_by": "vision_model", "model": loaded.model}
                          if loaded.transcribed else None)
            cleaned = cleaner.clean_pages(loaded.pages)
            if not cleaned:
                raise AppException(ErrorCode.FILE_ERROR, "文档清洗后没有剩余内容")

            chunker = get_chunker(settings.RAG_CHUNKING_STRATEGY)
            if chunker.strategy_name == "fixed":
                chunk_result = chunker.chunk(
                    cleaned,
                    chunk_size=settings.CHUNK_SIZE,
                    chunk_overlap=settings.CHUNK_OVERLAP,
                )
            else:
                effective_child_size = min(settings.RAG_CHILD_CHUNK_SIZE, settings.CHUNK_SIZE)
                effective_child_overlap = min(
                    settings.RAG_CHILD_CHUNK_OVERLAP,
                    settings.CHUNK_OVERLAP,
                    max(0, effective_child_size - 1),
                )
                chunk_result = chunker.chunk(
                    cleaned,
                    chunk_size=effective_child_size,
                    chunk_overlap=effective_child_overlap,
                    parent_chunk_size=settings.RAG_PARENT_CHUNK_SIZE,
                )
            if not chunk_result.children:
                raise AppException(ErrorCode.FILE_ERROR, "文档切分后没有产生任何内容块")

            _purge_vectors(doc.id)
            document_chunk_repository.delete_by_document(db, doc.id)
            document_parent_chunk_repository.delete_by_document(db, doc.id)
            db.commit()

            parent_id_map = document_parent_chunk_repository.bulk_create(
                db, doc.id, chunk_result.parents, meta=chunk_meta
            )
            child_rows = [
                (
                    c.chunk_index,
                    c.page_number,
                    c.content,
                    parent_id_map.get(c.parent_index) if c.parent_index is not None else None,
                    c.section_path,
                )
                for c in chunk_result.children
            ]
            document_chunk_repository.bulk_create(db, doc.id, child_rows, meta=chunk_meta)

            doc.chunk_count = len(chunk_result.children)
            doc.char_count = sum(len(c.content) for c in chunk_result.children)
            doc.status = STATUS_COMPLETED
            doc.vector_status = VECTOR_STATUS_NONE
            doc.vectorized_at = None
            doc.error_msg = None
            db.commit()
            logger.info(
                "文档处理完成 doc_id=%s strategy=%s parents=%s chunks=%s chars=%s",
                doc.id, chunker.strategy_name, len(chunk_result.parents),
                doc.chunk_count, doc.char_count,
            )
        except AppException as e:
            # 业务异常：message 是写给用户看的，原样落库
            logger.warning("文档处理失败 doc_id=%s code=%s msg=%s", document_id, e.code, e.message)
            _mark_failed(db, document_id, e.message)
        except Exception:
            # 未预期异常：完整堆栈只进日志，不落库（避免把绝对路径/SQL 细节返回给客户端）
            # ⚠️ 这里只能用 `document_id` 这个普通 int，不能写 `doc.id` —— 见 `_mark_failed`。
            logger.exception("文档处理出现未预期异常 doc_id=%s", document_id)
            _mark_failed(db, document_id, "文档处理失败，请查看服务端日志")


# ==================== 查询 ====================


def list_documents(
    db: Session,
    user: User,
    kb_id: int | None = None,
    *,
    limit: int | None = None,
    offset: int = 0,
) -> list[Document]:
    """列文档（支持可选分页 limit/offset）。"""
    if kb_id is not None:
        knowledge_service.ensure_kb_permission(db, user, kb_id, knowledge_service.PERM_READ)
        return document_repository.list_by_kb(db, kb_id, limit=limit, offset=offset)

    allowed = knowledge_service.get_accessible_kb_ids(db, user)
    if allowed is None:
        # None = 系统管理员，不受限
        return document_repository.list_all(db, limit=limit, offset=offset)
    return document_repository.list_by_kb_ids(db, allowed, limit=limit, offset=offset)



def get_document(db: Session, user: User, document_id: int) -> Document:
    doc = document_repository.get_by_id(db, document_id)
    if doc is None:
        raise AppException(ErrorCode.NOT_FOUND, NO_ACCESS_MSG)
    _ensure_doc_read(db, user, doc)
    return doc


def _ensure_doc_read(db: Session, user: User, doc: Document) -> None:
    """文档权限 = 它所属知识库的权限。没有独立于知识库的文档权限。"""
    try:
        knowledge_service.ensure_kb_permission(
            db, user, doc.knowledge_base_id, knowledge_service.PERM_READ
        )
    except AppException:
        # 把知识库的"不存在/无权限"换成文档口径，避免从 message 反推出知识库是否存在
        raise AppException(ErrorCode.NOT_FOUND, NO_ACCESS_MSG)


def get_chunk_with_document(
    db: Session, user: User, chunk_id: int
) -> tuple[DocumentChunk, Document]:
    chunk = document_chunk_repository.get_by_id(db, chunk_id)
    if chunk is None:
        raise AppException(ErrorCode.NOT_FOUND, NO_ACCESS_MSG)
    doc = get_document(db, user, chunk.document_id)
    return chunk, doc


def get_chunk_detail_bundle(
    db: Session, user: User, chunk_id: int
) -> tuple[DocumentChunk, Document, str | None, int | None, int | None]:
    """引用溯源完整视图：返回 `(chunk, doc, parent_content, prev_chunk_id, next_chunk_id)`。"""
    chunk, doc = get_chunk_with_document(db, user, chunk_id)
    parent_content: str | None = None
    if chunk.parent_id is not None:
        parent = document_parent_chunk_repository.get_by_id(db, chunk.parent_id)
        if parent is not None:
            parent_content = parent.content
    prev_id, next_id = document_chunk_repository.get_neighbor_ids(
        db, chunk.document_id, chunk.chunk_index
    )
    return chunk, doc, parent_content, prev_id, next_id


def list_chunks(
    db: Session,
    user: User,
    document_id: int,
    *,
    limit: int | None = None,
    offset: int = 0,
):
    doc = get_document(db, user, document_id)
    return document_chunk_repository.list_by_document(db, doc.id, limit=limit, offset=offset)


# ==================== 生命周期治理 / 重试 / 下载 ====================


def _ensure_doc_write(db: Session, user: User, document_id: int) -> Document:
    doc = document_repository.get_by_id(db, document_id)
    if doc is None:
        raise AppException(ErrorCode.NOT_FOUND, NO_ACCESS_MSG)
    try:
        knowledge_service.ensure_kb_permission(
            db, user, doc.knowledge_base_id, knowledge_service.PERM_WRITE
        )
    except AppException:
        raise AppException(ErrorCode.NOT_FOUND, NO_ACCESS_MSG)
    return doc


def update_document_metadata(
    db: Session,
    user: User,
    document_id: int,
    *,
    version_tag: str | None = None,
    effective_date: date | None = None,
    fields_set: set[str],
) -> Document:
    """更新文档的版本标签与生效日期（需要对该库有 write 权限）。"""
    doc = _ensure_doc_write(db, user, document_id)
    if "version_tag" in fields_set:
        clean = version_tag.strip() if isinstance(version_tag, str) else None
        doc.version_tag = clean or None
    if "effective_date" in fields_set:
        doc.effective_date = effective_date
    db.commit()
    db.refresh(doc)
    logger.info(
        "更新文档元数据 doc_id=%s version_tag=%r effective_date=%s by=%s",
        doc.id, doc.version_tag, doc.effective_date, user.username,
    )
    return doc


def supersede_document(
    db: Session, user: User, document_id: int, *, superseded_by_id: int
) -> Document:
    """将旧文档标记为被同一知识库内的新文档取代（检索会自动过滤旧文档）。"""
    doc = _ensure_doc_write(db, user, document_id)
    if superseded_by_id == doc.id:
        raise AppException(ErrorCode.PARAM_ERROR, "不能将文档标记为被自己取代")

    successor = document_repository.get_by_id(db, superseded_by_id)
    if successor is None or successor.knowledge_base_id != doc.knowledge_base_id:
        raise AppException(ErrorCode.NOT_FOUND, "新版文档不存在或不属于同一知识库")

    # 简单防环：禁止 A -> B -> A 或指向一个已指向本节点的链路
    cursor = successor
    visited = {doc.id}
    while cursor is not None and cursor.superseded_by_id is not None:
        if cursor.superseded_by_id in visited:
            raise AppException(ErrorCode.PARAM_ERROR, "取代关系不能形成闭环")
        visited.add(cursor.id)
        cursor = document_repository.get_by_id(db, cursor.superseded_by_id)

    document_repository.mark_superseded(db, old_id=doc.id, by_id=successor.id)
    db.commit()
    db.refresh(doc)
    logger.info("文档已标记被取代 old_id=%s by_id=%s by=%s", doc.id, successor.id, user.username)
    return doc


def set_document_retired(
    db: Session, user: User, document_id: int, *, retired: bool = True
) -> Document:
    """废止或恢复文档（retired=True 写入废止时间，False 恢复）。"""
    doc = _ensure_doc_write(db, user, document_id)
    if retired:
        document_repository.mark_retired(
            db, document_id=doc.id, when=datetime.now(timezone.utc).replace(tzinfo=None)
        )
    else:
        document_repository.clear_retired(db, document_id=doc.id)
    db.commit()
    db.refresh(doc)
    logger.info("更新文档废止状态 doc_id=%s retired=%s by=%s", doc.id, retired, user.username)
    return doc


def retry_document(
    db: Session,
    user: User,
    document_id: int,
    *,
    background_tasks: BackgroundTasks | None = None,
) -> tuple[Document, IngestionJob]:
    """重新解析文档（创建持久化 IngestionJob 并按 WORKER_MODE 投递）。"""
    doc = _ensure_doc_write(db, user, document_id)
    doc.status = STATUS_PENDING
    doc.error_msg = None
    db.commit()

    job = ingestion_service.enqueue_document_ingest(db, doc=doc, created_by=user.id)
    ingestion_service.dispatch_job(job.id, background_tasks=background_tasks)
    logger.info("重新入队解析文档 doc_id=%s job_id=%s by=%s", doc.id, job.id, user.username)
    return doc, job


def download_document(db: Session, user: User, document_id: int) -> tuple[Document, bytes]:
    """鉴权读取原文件字节（需要对该知识库有 read 权限）。"""
    doc = get_document(db, user, document_id)
    content = file_storage.read_document_bytes(doc.file_path, storage_key=doc.storage_key)
    return doc, content


# ==================== 删除 ====================


def delete_document(db: Session, user: User, document_id: int) -> None:
    doc = _ensure_doc_write(db, user, document_id)

    file_path = doc.file_path
    storage_key = doc.storage_key
    filename = doc.filename
    document_repository.delete(db, doc)  # chunk 由 cascade 一起删
    db.commit()

    # 数据库删成功之后再删磁盘/对象存储文件：反过来的话，文件删了而事务回滚，
    # 就会留下一条指向不存在文件的记录，点开就报错
    file_storage.delete_file(file_path, storage_key=storage_key)
    file_storage.remove_dir_if_empty(Path(file_path).parent)
    _purge_vectors(document_id)
    logger.info("删除文档 doc_id=%s filename=%s by=%s", document_id, filename, user.username)


def _purge_vectors(document_id: int) -> None:
    """尽力清掉 Milvus 里属于这份文档的向量。

    **局部 import 是故意的**：文档删除这条链路不该依赖 Milvus。
    数据库记录和磁盘文件都已经删掉了，此时向量库连不上只能说明它现在不可用，
    不该让整个删除接口失败（否则会出现"删不掉的文档"）。
    所以这里吃掉所有异常，只记 warning。
    """
    try:
        from app.rag import vector_store

        removed = vector_store.delete_by_document(document_id)
        if removed:
            # 删除同样要落盘：不落盘的删除记录在服务端重启后可能没生效 ——
            # 已删文档的向量会"复活"，变成命中却取不到正文的孤儿向量
            logger.info("已清理向量 doc_id=%s count=%s flushed=%s",
                        document_id, removed, vector_store.flush())
    except Exception as e:  # noqa: BLE001
        logger.warning("清理向量失败（不影响文档删除）doc_id=%s err=%s", document_id, e)
