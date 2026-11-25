"""文档与 chunk 的请求 / 响应模型。"""

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator


class DocumentOut(BaseModel):
    """文档信息。

    **刻意不包含 file_path、stored_name 与 storage_key**：
    这些是服务器内部存储路径，回给客户端等于把目录/对象键结构告诉外人，
    排查问题也用不上。
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    knowledge_base_id: int
    uploader_id: int
    filename: str
    file_type: str
    file_size: int
    status: str
    vector_status: str = "none"
    vectorized_at: datetime | None = None
    chunk_count: int
    char_count: int
    error_msg: str | None = None
    content_hash: str | None = None
    source_type: str = "upload"
    effective_date: date | None = None
    version_tag: str | None = None
    superseded_by_id: int | None = None
    retired_at: datetime | None = None
    is_current: bool = True
    job_id: int | None = None
    created_at: datetime
    updated_at: datetime

    @model_validator(mode="after")
    def _compute_is_current(self) -> "DocumentOut":
        self.is_current = self.superseded_by_id is None and self.retired_at is None
        return self


class DocumentMetadataUpdate(BaseModel):
    """更新文档时效/版本元数据（仅更新传入字段；传 null 可清空）。"""

    version_tag: str | None = Field(default=None, max_length=64, description="版本标签，如 2025修订")
    effective_date: date | None = Field(default=None, description="制度生效日期 YYYY-MM-DD")


class DocumentSupersedeRequest(BaseModel):
    """将当前文档标记为被新版文档取代。"""

    superseded_by_id: int = Field(gt=0, description="新版文档 id（需位于同一知识库）")


class DocumentRetireRequest(BaseModel):
    """废止或恢复文档。"""

    retired: bool = Field(default=True, description="True=废止，False=恢复")


class DocumentStatusOut(BaseModel):
    """前端轮询处理进度用，字段刻意少，轮询时传输量小。"""

    id: int
    status: str
    chunk_count: int
    error_msg: str | None = None


class ChunkDetailOut(BaseModel):
    """引用溯源用的一个块：完整正文 + 它出自哪儿。

    与 `ChunkOut` 的区别（**刻意分成两个**，不复用）：
      · `ChunkOut`      —— 切分结果列表用，不带文档信息（调用方已知文档）
      · `ChunkDetailOut` —— 溯源弹窗用，必须自带文档名/页码/知识库，
        否则前端拿到一个 chunk_id 还得再查一次文档
    """
    model_config = ConfigDict(from_attributes=True)

    id: int
    document_id: int
    document_name: str = Field(description="原始文件名（展示用）")
    knowledge_base_id: int
    chunk_index: int = Field(description="在文档内的序号，从 0 开始")
    page_number: int | None = None
    char_count: int
    content: str = Field(description="**完整**正文（不是问答里的 snippet 摘要）")
    section_path: str | None = Field(default=None, description="所属章节路径")
    parent_id: int | None = Field(default=None, description="所属父块 id")
    parent_content: str | None = Field(default=None, description="所属完整父章节正文（用于一键展开上下文）")
    prev_chunk_id: int | None = Field(default=None, description="前一个切块 id")
    next_chunk_id: int | None = Field(default=None, description="后一个切块 id")


class ChunkOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    chunk_index: int
    page_number: int | None = None
    char_count: int
    section_path: str | None = None
    parent_id: int | None = None
    content: str


class UploadConfigOut(BaseModel):
    """上传约束（给前端取 `accept` 白名单用）。

    为什么要这个接口：白名单的权威是 `.env` 的 `ALLOWED_EXTENSIONS`，而前端曾经
    在 Documents.vue 里**又硬编码了一份** —— 改了 .env 之后，前端会继续放出一个
    服务端必拒的格式（2026-10-15 评审指出）。接口化之后，这份清单只剩一处权威。
    """

    allowed_extensions: list[str] = Field(
        description="允许上传的扩展名（小写、不带点），如 pdf / docx —— 前端用它拼 accept"
    )
