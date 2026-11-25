"""外部数据源连接器契约。"""

from app.ingestion.connectors.base import DocumentConnector, SourceDocument, UploadConnector

__all__ = ["DocumentConnector", "SourceDocument", "UploadConnector"]
