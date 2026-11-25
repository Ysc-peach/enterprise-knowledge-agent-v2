"""文档表。"""

from datetime import date, datetime
from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, Date, DateTime, ForeignKey, Integer, String, Text, and_, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.document_chunk import DocumentChunk
    from app.models.document_parent_chunk import DocumentParentChunk
    from app.models.ingestion_job import IngestionJob
    from app.models.knowledge_base import KnowledgeBase
    from app.models.user import User

# 文档处理状态。用字符串而不是枚举表：
# 状态集合是代码里固定的四种流转，没有"让管理员自己加状态"的需求，
# 建一张状态字典表只增加一次 JOIN。
STATUS_PENDING = "pending"
STATUS_PROCESSING = "processing"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"
ALL_STATUSES = (STATUS_PENDING, STATUS_PROCESSING, STATUS_COMPLETED, STATUS_FAILED)

# 文档向量化状态：与文本解析状态正交，便于排查"解析完成但尚未入向量库"的问题
VECTOR_STATUS_NONE = "none"
VECTOR_STATUS_PROCESSING = "processing"
VECTOR_STATUS_INDEXED = "indexed"
VECTOR_STATUS_FAILED = "failed"
ALL_VECTOR_STATUSES = (
    VECTOR_STATUS_NONE,
    VECTOR_STATUS_PROCESSING,
    VECTOR_STATUS_INDEXED,
    VECTOR_STATUS_FAILED,
)


class Document(Base):
    """一份上传到知识库的文件。

    为什么 filename 和 stored_name 要分两个字段：
      filename    —— 用户看到的原始文件名，可能重名、可能含中文空格、可能含 ../ 
      stored_name —— 磁盘上的实际文件名（uuid + 扩展名），唯一且安全
    两者分开之后，磁盘路径永远由服务端生成，客户端传什么都不影响落盘位置。
    """

    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    knowledge_base_id: Mapped[int] = mapped_column(
        ForeignKey("knowledge_bases.id", ondelete="CASCADE"), index=True, nullable=False
    )
    uploader_id: Mapped[int] = mapped_column(
        ForeignKey("users.id"), index=True, nullable=False, comment="上传者"
    )

    filename: Mapped[str] = mapped_column(
        String(255), nullable=False, comment="原始文件名（展示用）"
    )
    stored_name: Mapped[str] = mapped_column(
        String(255), nullable=False, comment="磁盘文件名（uuid，服务端生成）"
    )
    file_path: Mapped[str] = mapped_column(
        String(512), nullable=False, comment="绝对路径，仅服务端使用，不对客户端暴露"
    )
    file_type: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="扩展名，小写不带点：pdf / txt / md"
    )
    file_size: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="字节数")

    status: Mapped[str] = mapped_column(
        String(16), default=STATUS_PENDING, server_default=STATUS_PENDING,
        index=True, nullable=False, comment="pending / processing / completed / failed",
    )
    chunk_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    char_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False, comment="清洗后总字符数"
    )
    error_msg: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="处理失败原因（给用户看的，不含堆栈）"
    )

    # ---- 时效：现行 / 被取代 / 已废止 ----
    # 语义规则只有一条，判定实现见本文件末尾的 is_current()：
    #     现行 ≡ superseded_by_id IS NULL AND retired_at IS NULL
    # 刻意**不加第三个 is_current 布尔列**：它能由这两个字段推出来，多存一份
    # 就迟早和前两个不一致（"同一个事实有两个落点"正是这类字段唯一的死法）。
    # 四列全部可空、无 server_default：老数据 NULL 即"现行"，升级不需要回填脚本。
    effective_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="制度生效日；空=未知，不等于已过期"
    )
    version_tag: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="人写的版本标记，如 2024修订"
    )
    superseded_by_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("documents.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
        comment="指向取代它的那份；非空即不再现行",
    )
    retired_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="废止时间；非空即不现行"
    )

    # ---- V2.0：内容去重、向量索引状态、存储键与来源抽象 ----
    content_hash: Mapped[str | None] = mapped_column(
        String(64), index=True, nullable=True, comment="文件 SHA256 哈希（同库去重/版本识别）"
    )
    vector_status: Mapped[str] = mapped_column(
        String(16),
        default=VECTOR_STATUS_NONE,
        server_default=VECTOR_STATUS_NONE,
        index=True,
        nullable=False,
        comment="none / processing / indexed / failed",
    )
    vectorized_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="最近一次向量化完成时间"
    )
    source_type: Mapped[str] = mapped_column(
        String(32),
        default="upload",
        server_default="upload",
        nullable=False,
        comment="来源类型：upload / connector",
    )
    source_uri: Mapped[str | None] = mapped_column(
        String(1024), nullable=True, comment="外部来源标识（DocumentConnector 预留）"
    )
    storage_key: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="StorageBackend 对象键（如 {kb_id}/{stored_name}）"
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )

    knowledge_base: Mapped["KnowledgeBase"] = relationship(
        back_populates="documents", lazy="joined"
    )
    uploader: Mapped["User"] = relationship(lazy="joined")

    # 删除文档时连带删掉它的 chunk、父块与后台任务，不留孤儿行
    chunks: Mapped[list["DocumentChunk"]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
    )
    parent_chunks: Mapped[list["DocumentParentChunk"]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
    )
    ingestion_jobs: Mapped[list["IngestionJob"]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<Document id={self.id} filename={self.filename!r} status={self.status!r}>"


def is_current(doc: "Document | None") -> bool:
    """这份文档现在还可不可信。

    规则只有一条：**既没被取代、也没被废止** 才算现行。

    `effective_date` 刻意不参与判定 —— 它回答的是"从什么时候开始算"，
    不是"还算不算数"。混进来的话，一份未来生效的文档会同时"存在"和"不可用"，
    而这两种状态的处理方式完全不同。

    `None`（文档行取不到）按**不现行**处理：宁可不引用，也不引用一份查不到的东西。

    ⚠️ 与 `superseded_by_id` 的 `ondelete="SET NULL"` 有关的一个后果，
    要知道而不是要惊讶：**删掉新版会让旧版重新变成现行**。
    这对应"撤回一次错误的发布"，是刻意接受的行为。
    """
    return doc is not None and doc.superseded_by_id is None and doc.retired_at is None


def current_document_condition():
    """SQL 版的 is_current()。给检索加"只要现行"的过滤时用这个，**别手抄一遍**。

    同一个规则现在有两个形态：Python 侧 `is_current()`（回库之后逐条判），
    SQL 侧这个（在库里就把非现行挡掉）。两处必须同步改，所以有一条用例
    （`tests/test_freshness.py::test_sql_condition_agrees_with_is_current`）
    拿同一批数据比对两者结果 —— 漂移了它会红。

    每次调用返回新对象而不是共享一个 clause：SQLAlchemy 的表达式可以被复用，
    但共享条件对象在两条分支里各自拼进不同语句，将来谁加了 `.where()` 变体
    就会互相影响。
    """
    return and_(
        Document.superseded_by_id.is_(None),
        Document.retired_at.is_(None),
    )
