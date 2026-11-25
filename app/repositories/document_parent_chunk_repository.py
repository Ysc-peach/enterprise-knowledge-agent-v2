"""文档父切分块的数据访问层（Parent-Child 检索模型）。"""

from sqlalchemy import delete as sa_delete, select
from sqlalchemy.orm import Session

from app.models.document_parent_chunk import DocumentParentChunk
from app.rag.chunkers import ParentBlock


def get_by_id(db: Session, parent_id: int) -> DocumentParentChunk | None:
    return db.get(DocumentParentChunk, parent_id)


def get_by_ids(db: Session, parent_ids: list[int]) -> list[DocumentParentChunk]:
    if not parent_ids:
        return []
    stmt = select(DocumentParentChunk).where(DocumentParentChunk.id.in_(parent_ids))
    return list(db.scalars(stmt))


def list_by_document(db: Session, document_id: int) -> list[DocumentParentChunk]:
    stmt = (
        select(DocumentParentChunk)
        .where(DocumentParentChunk.document_id == document_id)
        .order_by(DocumentParentChunk.parent_index)
    )
    return list(db.scalars(stmt))


def bulk_create(
    db: Session,
    document_id: int,
    parents: list[ParentBlock],
    *,
    meta: dict | None = None,
) -> dict[int, int]:
    """批量写入父块，返回 `{parent_index: db_parent_id}` 供子块绑定外键。"""
    if not parents:
        return {}
    rows = [
        DocumentParentChunk(
            document_id=document_id,
            parent_index=p.parent_index,
            section_path=p.section_path,
            page_number=p.page_number,
            content=p.content,
            char_count=len(p.content),
            meta=meta,
        )
        for p in parents
    ]
    db.add_all(rows)
    db.flush()
    return {row.parent_index: row.id for row in rows}


def delete_by_document(db: Session, document_id: int) -> int:
    result = db.execute(
        sa_delete(DocumentParentChunk).where(DocumentParentChunk.document_id == document_id)
    )
    db.flush()
    return result.rowcount or 0
