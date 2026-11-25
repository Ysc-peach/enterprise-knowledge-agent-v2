"""文档父切分块表（Parent-Child 检索模型，V2.0 建表 / V2.1 启用）。

子块（document_chunks）保持小颗粒度用于高精度召回，父块存更大上下文（章节/段落），
检索命中子块后按 parent_id 回查父块拼装给 LLM，减少断章取义。
"""

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.document import Document


class DocumentParentChunk(Base):
    __tablename__ = "document_parent_chunks"
    __table_args__ = (
        UniqueConstraint("document_id", "parent_index", name="uq_doc_parent_index"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True, nullable=False
    )
    parent_index: Mapped[int] = mapped_column(
        Integer, nullable=False, comment="在文档内的父块序号，从 0 开始"
    )
    section_path: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="所属章节路径，如 总则 > 考勤制度"
    )
    page_number: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="起始页码（PDF 从 1 开始；纯文本为 NULL）"
    )
    content: Mapped[str] = mapped_column(Text, nullable=False, comment="父块完整正文")
    char_count: Mapped[int] = mapped_column(Integer, nullable=False, comment="父块字符数")
    meta: Mapped[dict | None] = mapped_column(
        JSON, nullable=True, comment="预留扩展：来源、标题层级等"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False
    )

    document: Mapped["Document"] = relationship(back_populates="parent_chunks")

    def __repr__(self) -> str:
        return (
            f"<DocumentParentChunk doc={self.document_id} idx={self.parent_index} "
            f"chars={self.char_count}>"
        )
