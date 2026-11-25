"""可插拔切分策略（ChunkingStrategy）：固定定长 vs 结构感知父子分层索引。

两种策略并存，通过 `settings.RAG_CHUNKING_STRATEGY` 切换：
  1. `fixed`（基线）—— 复用原有 `splitter.split_pages`（600/100），不产生父块；
  2. `structure_parent_child`（V2.1 默认）——
     - 按 Markdown 标题（# / ## / ### / ####）及中文制度章节标题（第一章 / 1.1 / 一、）
       构建层级 `section_path`（如 `第三章 休假管理 > 3.2 年假天数`）；
     - 识别 Markdown 表格块（`| a | b |` + `| --- | --- |`），超长跨块切分时
       **自动在每一段续块顶部保留表头行**，避免表格后半截丢失列语义；
     - 输出两层结构：
       · `ParentBlock`（约 1200~1500 字，按章节聚合）→ 写入 `document_parent_chunks`，供生成回拼与原文展开；
       · `ChildBlock`（约 300~400 字，带 `parent_index` 与 `section_path`）→ 写入 `document_chunks` 与 Milvus，提高召回精度。
"""

from dataclasses import dataclass
import re
from typing import Protocol, runtime_checkable

from app.rag import splitter

PageText = tuple[int | None, str]

_MD_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")
_CN_CHAPTER_RE = re.compile(r"^(第[一二三四五六七八九十百0-9]+[章节篇部分])[\s：:·、]*(.*)$")
_NUM_SECTION_RE = re.compile(r"^(\d+(?:\.\d+){1,3})\s+(.+?)\s*$")
_TABLE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|(?:\s*:?-{2,}:?\s*\|)+\s*$")


@dataclass(frozen=True)
class ParentBlock:
    parent_index: int
    section_path: str | None
    page_number: int | None
    content: str


@dataclass(frozen=True)
class ChildBlock:
    chunk_index: int
    parent_index: int | None
    section_path: str | None
    page_number: int | None
    content: str


@dataclass(frozen=True)
class ChunkingResult:
    parents: list[ParentBlock]
    children: list[ChildBlock]


@runtime_checkable
class ChunkingStrategy(Protocol):
    strategy_name: str

    def chunk(
        self,
        pages: list[PageText],
        *,
        chunk_size: int,
        chunk_overlap: int,
        parent_chunk_size: int = 1500,
    ) -> ChunkingResult:
        ...


class FixedChunker:
    """传统固定长度切分策略（向后兼容旧基线，便于评测消融对照）。"""

    strategy_name = "fixed"

    def chunk(
        self,
        pages: list[PageText],
        *,
        chunk_size: int,
        chunk_overlap: int,
        parent_chunk_size: int = 1500,
    ) -> ChunkingResult:
        raw = splitter.split_pages(pages, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
        children = [
            ChildBlock(
                chunk_index=idx,
                parent_index=None,
                section_path=None,
                page_number=page_no,
                content=content,
            )
            for idx, page_no, content in raw
        ]
        return ChunkingResult(parents=[], children=children)


def _detect_heading(line: str) -> tuple[int, str] | None:
    """检测标题行，返回 `(level 1..4, title)` 或 `None`。"""
    s = line.strip()
    if not s or len(s) > 80:
        return None

    m = _MD_HEADING_RE.match(s)
    if m:
        return len(m.group(1)), m.group(2).strip()

    m = _CN_CHAPTER_RE.match(s)
    if m:
        head = m.group(1)
        rest = m.group(2).strip()
        level = 1 if ("章" in head or "篇" in head or "部分" in head) else 2
        title = f"{head} {rest}".strip() if rest else head
        return level, title

    m = _NUM_SECTION_RE.match(s)
    if m:
        num = m.group(1)
        rest = m.group(2).strip()
        # 避免把 "3.5 万元" 之类的普通正文句子误判为章节标题
        if len(rest) <= 40 and not rest.endswith(("。", "！", "？", "；", ".", "!", "?")):
            level = min(4, num.count(".") + 1)
            return level, f"{num} {rest}"
    return None


def _split_table_preserving_header(table_lines: list[str], max_len: int) -> list[str]:
    """把 Markdown 表格切成每块 <= max_len，每段自动保留表头与分隔行。"""
    if not table_lines:
        return []
    full = "\n".join(table_lines)
    if len(full) <= max_len:
        return [full]

    has_sep = len(table_lines) >= 2 and bool(_TABLE_SEP_RE.match(table_lines[1]))
    header_lines = table_lines[:2] if has_sep else table_lines[:1]
    body_lines = table_lines[len(header_lines):]
    if not body_lines:
        return [full[:max_len]]

    header_text = "\n".join(header_lines)
    chunks: list[str] = []
    cur_rows: list[str] = []
    cur_len = len(header_text)

    for row in body_lines:
        add_len = 1 + len(row)
        if cur_rows and cur_len + add_len > max_len:
            chunks.append(header_text + "\n" + "\n".join(cur_rows))
            cur_rows = [row]
            cur_len = len(header_text) + add_len
        else:
            cur_rows.append(row)
            cur_len += add_len

    if cur_rows:
        chunks.append(header_text + "\n" + "\n".join(cur_rows))
    return chunks


def _extract_sections(pages: list[PageText]) -> list[tuple[int | None, str | None, list[tuple[str, list[str]]]]]:
    """把页面解析为有序的章节单元：[(page_number, section_path, blocks), ...]。

    其中每个 block 为 `("table", lines)` 或 `("text", lines)`。
    """
    heading_stack: list[tuple[int, str]] = []
    sections: list[tuple[int | None, str | None, list[tuple[str, list[str]]]]] = []

    def current_path() -> str | None:
        if not heading_stack:
            return None
        return " > ".join(title for _, title in heading_stack)[:500]

    for page_no, raw_text in pages:
        lines = (raw_text or "").splitlines()
        cur_blocks: list[tuple[str, list[str]]] = []
        cur_has_body = False
        cur_path = current_path()

        def flush_section(*, allow_heading_only: bool = False) -> None:
            nonlocal cur_blocks, cur_has_body
            if cur_blocks and (cur_has_body or allow_heading_only):
                sections.append((page_no, cur_path, cur_blocks))
            cur_blocks = []
            cur_has_body = False

        i = 0
        n = len(lines)
        while i < n:
            line = lines[i]
            stripped = line.strip()
            if not stripped:
                i += 1
                continue

            heading = _detect_heading(stripped)
            if heading is not None:
                # 连续空标题（如 # 总标题 紧跟 ## 第一节）不单独切出无正文的碎块，
                # 仅保留总标题在 heading_stack 中用于拼装层级 section_path
                flush_section(allow_heading_only=False)
                lvl, title = heading
                while heading_stack and heading_stack[-1][0] >= lvl:
                    heading_stack.pop()
                heading_stack.append((lvl, title))
                cur_path = current_path()
                cur_blocks.append(("text", [stripped]))
                i += 1
                continue

            if _TABLE_ROW_RE.match(stripped):
                tbl: list[str] = []
                while i < n and _TABLE_ROW_RE.match(lines[i].strip()):
                    tbl.append(lines[i].strip())
                    i += 1
                cur_blocks.append(("table", tbl))
                cur_has_body = True
                continue

            para: list[str] = []
            while i < n:
                s = lines[i].strip()
                if not s or _detect_heading(s) is not None or _TABLE_ROW_RE.match(s):
                    break
                para.append(s)
                i += 1
            if para:
                cur_blocks.append(("text", ["\n".join(para)]))
                cur_has_body = True

        flush_section(allow_heading_only=not sections)
    return sections


def _pack_units(units: list[str], max_len: int) -> list[str]:
    """按 max_len 顺序打包片段，不打碎可装下的完整单元。"""
    packed: list[str] = []
    buf = ""
    for unit in units:
        u = unit.strip()
        if not u:
            continue
        if not buf:
            buf = u
            continue
        if len(buf) + 2 + len(u) <= max_len:
            buf = f"{buf}\n\n{u}"
        else:
            packed.append(buf)
            buf = u
    if buf:
        packed.append(buf)
    return packed


class StructureParentChildChunker:
    """结构感知父子分层切分器（标题路径注入 + 表格表头保真 + Parent/Child 双层建块）。"""

    strategy_name = "structure_parent_child"

    def chunk(
        self,
        pages: list[PageText],
        *,
        chunk_size: int = 350,
        chunk_overlap: int = 60,
        parent_chunk_size: int = 1500,
    ) -> ChunkingResult:
        if chunk_size <= 0:
            raise ValueError("chunk_size 必须大于 0")
        if chunk_overlap < 0 or chunk_overlap >= chunk_size:
            raise ValueError("chunk_overlap 必须满足 0 <= overlap < chunk_size")
        parent_limit = max(parent_chunk_size, chunk_size)

        sections = _extract_sections(pages)
        parents: list[ParentBlock] = []
        children: list[ChildBlock] = []
        parent_idx = 0
        child_idx = 0

        for page_no, section_path, blocks in sections:
            # 1) 先把本章节内各 block 拆成 <= parent_limit 的父单元（表格保头）
            parent_units: list[tuple[str, str]] = []  # ("table"|"text", content)
            for kind, blines in blocks:
                if kind == "table":
                    for tbl_part in _split_table_preserving_header(blines, parent_limit):
                        parent_units.append(("table", tbl_part))
                else:
                    raw = "\n".join(blines).strip()
                    if not raw:
                        continue
                    if len(raw) <= parent_limit:
                        parent_units.append(("text", raw))
                    else:
                        for part in splitter.split_text(raw, parent_limit, min(chunk_overlap, parent_limit // 4)):
                            parent_units.append(("text", part))

            # 2) 将相邻父单元合并为不超过 parent_limit 的 ParentBlock
            packed_parents = _pack_units([u for _, u in parent_units], parent_limit)
            for p_text in packed_parents:
                p_block = ParentBlock(
                    parent_index=parent_idx,
                    section_path=section_path,
                    page_number=page_no,
                    content=p_text,
                )
                parents.append(p_block)

                # 3) 将当前父块细分为高精度 ChildBlock（保留表头）
                c_pieces = self._split_parent_to_children(p_text, chunk_size, chunk_overlap)
                for piece in c_pieces:
                    children.append(
                        ChildBlock(
                            chunk_index=child_idx,
                            parent_index=parent_idx,
                            section_path=section_path,
                            page_number=page_no,
                            content=piece,
                        )
                    )
                    child_idx += 1

                parent_idx += 1

        return ChunkingResult(parents=parents, children=children)

    @staticmethod
    def _split_parent_to_children(parent_text: str, chunk_size: int, chunk_overlap: int) -> list[str]:
        if len(parent_text) <= chunk_size:
            return [parent_text]

        # 把父块内混排的表格与普通文本分别按语义切子块，表格每块保头
        lines = parent_text.splitlines()
        out: list[str] = []
        text_buf: list[str] = []
        i = 0
        n = len(lines)

        def flush_text_buf() -> None:
            nonlocal text_buf
            joined = "\n".join(text_buf).strip()
            text_buf = []
            if joined:
                out.extend(splitter.split_text(joined, chunk_size, chunk_overlap))

        while i < n:
            if _TABLE_ROW_RE.match(lines[i].strip()):
                flush_text_buf()
                tbl: list[str] = []
                while i < n and _TABLE_ROW_RE.match(lines[i].strip()):
                    tbl.append(lines[i].strip())
                    i += 1
                out.extend(_split_table_preserving_header(tbl, chunk_size))
            else:
                text_buf.append(lines[i])
                i += 1
        flush_text_buf()
        return [c for c in out if c.strip()]


def get_chunker(strategy_name: str | None = None) -> ChunkingStrategy:
    """按配置返回切分策略实例（默认 structure_parent_child，可切回 fixed 做消融对照）。"""
    from app.config import settings

    name = (strategy_name or settings.RAG_CHUNKING_STRATEGY or "structure_parent_child").strip().lower()
    if name == "fixed":
        return FixedChunker()
    return StructureParentChildChunker()
