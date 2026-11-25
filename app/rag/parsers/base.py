"""可插拔文档解析器注册表（ParserRegistry）。

新增文件格式（如 .pptx / .html）只需实现 `DocumentParser` 并向 `default_registry` 注册，
无需修改上层 `loader.py` 或 `document_service.py`。
"""

import logging
from pathlib import Path
from typing import Protocol, runtime_checkable

from app.core.exceptions import AppException
from app.core.response import ErrorCode

logger = logging.getLogger(__name__)


@runtime_checkable
class DocumentParser(Protocol):
    """单格式文档解析器契约。"""

    extensions: tuple[str, ...]

    def parse(self, path: Path):
        """解析本地文件，返回 `loader.Loaded`。"""
        ...


class ParserRegistry:
    """按小写扩展名（不含点）分派文档解析器。"""

    def __init__(self) -> None:
        self._parsers: dict[str, DocumentParser] = {}

    def register(self, parser: DocumentParser) -> None:
        for ext in parser.extensions:
            clean = ext.lower().lstrip(".")
            if clean:
                self._parsers[clean] = parser

    def get(self, file_type: str) -> DocumentParser | None:
        return self._parsers.get((file_type or "").lower().lstrip("."))

    @property
    def supported_types(self) -> set[str]:
        return set(self._parsers.keys())


class XlsxParser:
    """Excel（.xlsx）表头保真解析器（openpyxl read_only 模式）。

    逐个工作表读取：
      - 输出 `## <SheetName>` 作为章节标题，便于后续结构切分生成 `section_path`；
      - 自动识别第一个非空行为表头，产出标准 Markdown 表格（含 `| --- |` 分隔行）；
      - 当单张表跨块切分时，StructureParentChildChunker 会自动在每个续块顶部复用表头行。
    """

    extensions = ("xlsx",)

    def parse(self, path: Path):
        from app.rag.loader import Loaded

        try:
            import openpyxl
        except ImportError as exc:
            raise AppException(
                ErrorCode.FILE_ERROR,
                "服务端未安装 openpyxl，暂无法解析 .xlsx 文件",
            ) from exc

        try:
            wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning("XLSX 打开失败 path=%s: %s", path, exc)
            raise AppException(ErrorCode.FILE_ERROR, "Excel 文件打开失败，文件可能已损坏") from exc

        sections: list[str] = []
        try:
            for sheet_name in wb.sheetnames:
                ws = wb[sheet_name]
                rows: list[list[str]] = []
                for raw_row in ws.iter_rows(values_only=True):
                    cells = [self._fmt_cell(v) for v in raw_row]
                    # 去掉行尾空单元格，保留中间空位对齐列结构
                    while cells and not cells[-1]:
                        cells.pop()
                    if any(cells):
                        rows.append(cells)

                if not rows:
                    continue

                max_cols = max(len(r) for r in rows)
                norm_rows = [r + [""] * (max_cols - len(r)) for r in rows]
                header = norm_rows[0]
                sep = ["---"] * max_cols
                md_lines = [
                    f"## {sheet_name}",
                    "| " + " | ".join(header) + " |",
                    "| " + " | ".join(sep) + " |",
                ]
                for data_row in norm_rows[1:]:
                    md_lines.append("| " + " | ".join(data_row) + " |")
                sections.append("\n".join(md_lines))
        finally:
            wb.close()

        content = "\n\n".join(sections).strip()
        if not content:
            raise AppException(ErrorCode.FILE_ERROR, "该 Excel 文件未解析出任何有效单元格内容")
        return Loaded(pages=[(None, content)])

    @staticmethod
    def _fmt_cell(value) -> str:
        if value is None:
            return ""
        text = str(value).strip()
        # 单元格内换行与竖线会破坏 Markdown 表格行结构，压平转义
        return " ".join(text.replace("|", "\\|").split())
