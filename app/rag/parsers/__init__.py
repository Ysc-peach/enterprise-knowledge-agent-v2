"""可插拔文档解析器包。"""

from app.rag.parsers.base import DocumentParser, ParserRegistry, XlsxParser

__all__ = ["DocumentParser", "ParserRegistry", "XlsxParser"]
