"""数据源连接器抽象（DocumentConnector）与默认文件上传实现。

设计目标：
  - 当前所有文档均经由 HTTP 上传进入，但底层文档记录已预留 `source_type` / `source_uri` / `content_hash`；
  - 未来对接飞书云文档 / Notion / Confluence / Git / 定时爬虫时，只需实现 `DocumentConnector`
    并产出 `SourceDocument`，即可直接复用同一套 SHA256 去重、存储、异步 Worker 解析与向量化管道。
"""

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Iterable, Protocol, runtime_checkable

from fastapi import UploadFile

from app.utils import file_storage


@dataclass(frozen=True)
class SourceDocument:
    """连接器产出的标准化源文档描述。"""

    filename: str
    saved_file: file_storage.SavedFile
    source_type: str = "upload"
    source_uri: str | None = None
    version_tag: str | None = None
    effective_date: date | None = None
    meta: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class DocumentConnector(Protocol):
    """外部数据源连接器协议。"""

    source_type: str

    def fetch(self, *, knowledge_base_id: int, **kwargs: Any) -> Iterable[SourceDocument]:
        """拉取一批待摄取的文档。"""
        ...


class UploadConnector:
    """Web 文件上传连接器（当前生产默认入口）。"""

    source_type = "upload"

    async def from_upload(
        self,
        upload: UploadFile,
        *,
        knowledge_base_id: int,
        version_tag: str | None = None,
        effective_date: date | None = None,
    ) -> SourceDocument:
        saved = await file_storage.save_upload(upload, knowledge_base_id)
        name = file_storage.display_filename(upload.filename or saved.stored_name)
        return SourceDocument(
            filename=name,
            saved_file=saved,
            source_type=self.source_type,
            source_uri=None,
            version_tag=version_tag,
            effective_date=effective_date,
        )

    def fetch(self, *, knowledge_base_id: int, **kwargs: Any) -> Iterable[SourceDocument]:
        """同步字节流批量导入入口（供 CLI / 测试 / 外部同步器使用）。"""
        items: list[tuple[str, bytes]] = kwargs.get("items") or []
        out: list[SourceDocument] = []
        for filename, data in items:
            saved = file_storage.save_bytes(data, filename, knowledge_base_id)
            out.append(
                SourceDocument(
                    filename=file_storage.display_filename(filename),
                    saved_file=saved,
                    source_type=self.source_type,
                )
            )
        return out
