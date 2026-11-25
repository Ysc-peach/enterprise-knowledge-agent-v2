"""文档解析：把上传的文件变成 [(页码, 文本), ...]。

为什么要单独一个文件：
解析是"换一种文件格式就要改"的部分。把它隔离在这里，
上层（Service）只认"页码 + 文本"这个统一结构，
将来加 Excel / HTML 只需要在本文件里多一个分支。

返回结构用 (page_number, text)：
  PDF   → 页码从 1 开始，一页一项
  DOCX  → 整篇一个字符串（跟 TXT/MD 一样没有页的概念；docx 的分页由渲染决定，
          同一份文件在不同编辑器里页数都不一样，硬编页号是假数据）
  TXT/MD → page_number 为 None（这类文件没有页的概念，硬编成 1 是假数据）
"""

import logging
from dataclasses import dataclass, field
from pathlib import Path

from docx import Document as DocxDocument
from docx.oxml.ns import qn

from pypdf import PdfReader

from app.config import settings
from app.core.exceptions import AppException
from app.core.response import ErrorCode
# 顶层导入而不是函数内 import：`_load_pdf` 里用 `ocr.transcribe_pdf(...)`，
# 测试要换掉的就是 `loader.ocr` 这个名字。函数内 import 会让 patch 静默失效 ——
# 那种测试"永远绿，但从未测过转录"。
from app.rag import ocr
from app.rag.parsers import ParserRegistry, XlsxParser

logger = logging.getLogger(__name__)

SUPPORTED_TYPES = {"pdf", "txt", "md", "markdown", "docx", "xlsx"}

# 文本文件编码尝试顺序。gb18030 覆盖 GBK/GB2312，是中文 Windows 记事本的历史默认编码，
# 不试它的话，用户拿记事本存的 TXT 会直接失败。
TEXT_ENCODINGS = ("utf-8-sig", "utf-8", "gb18030", "big5")

PageText = tuple[int | None, str]


@dataclass(frozen=True)
class Loaded:
    """解析结果：页面文本 + **这批文本是怎么来的**。

    为什么来源必须是返回值的一部分，而不是一个模块级标记或日志：
      · 下游（切块、引用展示）要读得到它才用得上；
      · 全局状态在并发处理时会串台 —— 一份扫描件和一份正常文档同时处理，
        后者会被标成"转录内容"，而它看起来完全正常。
    `transcribed=True` 意味着这些文本来自视觉模型，**不是文档自带的文字层**：
    它可能读错数字、也可能丢掉表格的列归属。引用链必须能把这个区别说给使用者听。
    """

    pages: list[PageText]
    transcribed: bool = False
    model: str | None = None


def _load_pdf(path: Path) -> Loaded:
    try:
        reader = PdfReader(str(path))
    except Exception as e:  # noqa: BLE001 — pypdf 的异常类型不稳定，统一转成文件异常
        # ⚠️ **原文只进日志**：pypdf 的异常里常带着文件的绝对路径，
        # 而 message 会经 document_service 落库、再由接口回给客户端 ——
        # 拼进去等于把服务端目录结构送出去。
        logger.warning("PDF 打开失败 path=%s: %s", path, e)
        raise AppException(ErrorCode.FILE_ERROR, "PDF 打开失败，文件可能已损坏") from e

    pages: list[PageText] = []
    for index, page in enumerate(reader.pages, start=1):
        try:
            text = page.extract_text() or ""
        except Exception as e:  # noqa: BLE001 — 单页坏掉不该让整篇失败
            logger.warning("PDF 第 %s 页解析失败，已跳过: %s", index, e)
            text = ""
        pages.append((index, text))

    # 全部页面都没抽到文字 → 基本是扫描件（图片型 PDF）。
    # 两条路，且默认走第二条：
    #   开 OCR_ENABLED → 交给版面模型转录（每页一次付费调用，且引入转录误差这一新层）
    #   关（默认）     → 判失败并说清原因。宁可让用户自己上传可复制文本的版本，
    #                   也不要系统悄悄拿一份可能把 4,800 读成 48,00 的文本去答题。
    if not any(t.strip() for _, t in pages):
        if not settings.OCR_ENABLED:
            raise AppException(
                ErrorCode.FILE_ERROR,
                "该 PDF 未解析出任何文本，可能是扫描件或图片型 PDF；"
                "扫描件转录未启用（OCR_ENABLED=false）",
            )
        logger.info("PDF 无文本层，转入扫描件转录 pages=%s path=%s", len(pages), path)
        return Loaded(pages=ocr.transcribe_pdf(path, len(pages)),
                      transcribed=True, model=settings.OCR_MODEL)
    return Loaded(pages=pages)


def _load_docx(path: Path) -> Loaded:
    """解析 .docx（Word）。

    **按文档流的原始顺序**取段落与表格 —— python-docx 的 `doc.paragraphs` /
    `doc.tables` 是分开列出的两个列表，直接用会把"表格夹在段落中间"的制度文档
    变成"所有段落 + 所有表格堆在末尾"，表格和它对应的上下文错位。
    所以遍历 body 的 XML 子节点，逐块判断是段落还是表格。

    表格转成 Markdown 行（`| a | b |`）：保留行列关系，模型读得懂；
    ⚠️ 合并单元格在 python-docx 里会把同一个格子的文本重复列出，这里不特殊处理
    —— 宁可多几段重复文字，也不要为它写一套脆弱的网格式重排。

    ⚠️ **已知边界（刻意不解析）**：页眉 / 页脚与文本框（textbox）里的文字 ——
    它们不在 body 的遍历里（页眉页脚挂在 section 上，文本框嵌在图形里），会被静默忽略。
    若制度文档把"版本号 / 生效日期"放页眉，这部分会缺失；README 已同步注明。
    """
    try:
        doc = DocxDocument(str(path))
    except Exception as e:  # noqa: BLE001 — python-docx 的异常类型不稳定，统一转文件异常
        # 同 PDF：原文（可能含绝对路径）只进日志，message 给人话
        logger.warning("DOCX 打开失败 path=%s: %s", path, e)
        raise AppException(ErrorCode.FILE_ERROR, "Word 文档打开失败，文件可能已损坏") from e

    from docx.table import Table
    from docx.text.paragraph import Paragraph

    lines: list[str] = []
    for child in doc.element.body.iterchildren():
        if child.tag == qn("w:p"):
            para = Paragraph(child, doc)
            text = (para.text or "").strip()
            if not text:
                continue
            # 识别 Word 标题样式（Heading 1..4 / 标题 1..4），转成 Markdown 标题以便提取 section_path
            style_name = (getattr(para.style, "name", None) or "").strip()
            heading_level = _docx_heading_level(style_name)
            if heading_level:
                lines.append(f"{'#' * heading_level} {text}")
            else:
                lines.append(text)
        elif child.tag == qn("w:tbl"):
            tbl_rows: list[list[str]] = []
            for row in Table(child, doc).rows:
                cells = [" ".join((c.text or "").replace("|", "\\|").split()) for c in row.cells]
                if any(cells):
                    tbl_rows.append(cells)
            if tbl_rows:
                max_cols = max(len(r) for r in tbl_rows)
                norm = [r + [""] * (max_cols - len(r)) for r in tbl_rows]
                lines.append("| " + " | ".join(norm[0]) + " |")
                if len(norm) > 1:
                    lines.append("| " + " | ".join(["---"] * max_cols) + " |")
                    for data_row in norm[1:]:
                        lines.append("| " + " | ".join(data_row) + " |")
    content = "\n".join(lines)

    # 一个字都没抽到 → 空文档 / 全是图片（本项目暂不处理 Word 内的图片）
    if not content.strip():
        raise AppException(
            ErrorCode.FILE_ERROR,
            "该 Word 文档未解析出任何文本（可能是空文档，或内容全在图片里）",
        )
    # 整篇一个字符串：docx 没有可靠的"页"概念，page_number 用 None（同 TXT/MD）
    return Loaded(pages=[(None, content)])


def _load_text(path: Path) -> Loaded:
    for encoding in TEXT_ENCODINGS:
        try:
            return Loaded(pages=[(None, path.read_text(encoding=encoding))])
        except UnicodeDecodeError:
            continue
        except OSError as e:
            # 同上：`OSError` 里带绝对路径，原文进日志、message 给人话
            logger.warning("文本读取失败 path=%s: %s", path, e)
            raise AppException(ErrorCode.FILE_ERROR, "文件读取失败，请重新上传") from e
    raise AppException(
        ErrorCode.FILE_ERROR,
        f"文本编码无法识别（已尝试 {' / '.join(TEXT_ENCODINGS)}）",
    )


def _docx_heading_level(style_name: str) -> int:
    """将 Word 段落样式名映射为 1~4 级标题，非标题返回 0。"""
    s = (style_name or "").strip().lower()
    if not s:
        return 0
    for prefix in ("heading ", "标题 ", "标题"):
        if s.startswith(prefix):
            tail = s[len(prefix):].strip()
            if tail.isdigit():
                return max(1, min(4, int(tail)))
    return 0


class _FuncParser:
    def __init__(self, extensions: tuple[str, ...], fn):
        self.extensions = extensions
        self._fn = fn

    def parse(self, path: Path) -> Loaded:
        return self._fn(path)


def _build_default_registry() -> ParserRegistry:
    reg = ParserRegistry()
    reg.register(_FuncParser(("pdf",), _load_pdf))
    reg.register(_FuncParser(("docx",), _load_docx))
    reg.register(_FuncParser(("txt", "md", "markdown"), _load_text))
    reg.register(XlsxParser())
    return reg


default_registry = _build_default_registry()


def load(path: Path, file_type: str) -> Loaded:
    """按 file_type 通过 ParserRegistry 解析文件。解析不出来一律抛 AppException(50001)。"""
    file_type = (file_type or "").lower().lstrip(".")
    parser = default_registry.get(file_type)
    if parser is None:
        raise AppException(ErrorCode.FILE_ERROR, f"不支持的文件类型：{file_type}")

    if not path.exists():
        raise AppException(ErrorCode.FILE_ERROR, "文件已丢失，无法处理")

    return parser.parse(path)
