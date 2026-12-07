# =====================================================================
# parser.py
# 这个文件负责把 MinerU 解析结果转换成项目内部的核心文档模型。
#
# MinerU 完成解析后，通常会返回一个 zip 文件。
# zip 中一般包含：
# - full.md        Markdown 格式的完整正文
# - layout.json    布局信息，后续可以用来提取页码和 bbox
# - 其他 JSON 文件  模型推理或中间处理结果
#
# 当前 parser 采用的策略：
# 1. 从 zip 中找到 full.md；
# 2. 读取 Markdown 文本；
# 3. 按 Markdown 标题和段落切成 Block；
# 4. 读取可选的 layout/middle JSON；
# 5. 用 layout 文本匹配补齐 page_no 和 bbox。
#
# 如果 zip 中没有 layout JSON，则保持 page_no=1、bbox=None 的旧行为。
# =====================================================================

# 启用现代化类型注解。
from __future__ import annotations

# io.BytesIO 用于把 bytes 包装成文件对象，交给 zipfile 读取。
import io
import hashlib

# json 用于读取可选的 layout/middle 结果。
import json

# re 用于识别 Markdown 标题、列表、表格等结构。
import re

# zipfile 用于读取 MinerU 返回的结果压缩包。
import zipfile

# dataclasses.replace 用于保留 metadata 之外的字段。
# difflib.SequenceMatcher 用于 Markdown 与 layout 文本的模糊匹配。
from dataclasses import dataclass, replace
from difflib import SequenceMatcher

# typing.Any 用于兼容不同 MinerU 版本的 JSON 结构。
from typing import Any

# pathlib.Path 用于表示本地 PDF 路径。
from pathlib import Path

# 导入项目核心模型。
# ParsedDocument 是全项目统一的文档模型。
# Page 和 Block 是 ParsedDocument 内部使用的结构。
from powerpaleontology_core import BBox, Block, Page, ParsedDocument

# 导入 MinerU Adapter 自己的异常类型。
# parser 遇到 zip 损坏、full.md 缺失、内容为空时抛出 MinerUResultError。
from .exceptions import MinerUResultError


# 匹配 Markdown 的 ATX 标题，例如：
# "# Introduction"
# "## Methods"
# "### 3.1 Dataset"
#
# 这个正则支持一级到六级标题。
_HEADING_PATTERN = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")

# 匹配 Markdown 中的图片，例如：
# ![figure](images/figure_1.jpg)
_IMAGE_PATTERN = re.compile(r"^!\[[^\]]*\]\([^)]+\)\s*$")

# 匹配 Markdown 中的无序列表或有序列表，例如：
# - item one
# * item two
# 1. item three
_LIST_PATTERN = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")

# 匹配 Markdown 表格行，例如：
# | column | value |
_TABLE_PATTERN = re.compile(r"^\s*\|")

# 常见 MinerU layout/middle 文件后缀。
_LAYOUT_MEMBER_SUFFIXES = (
    "layout.json",
    "middle.json",
)

# layout JSON 中可能出现的页码字段。
_PAGE_NUMBER_KEYS = ("page_no", "page_number", "page")
_PAGE_INDEX_KEYS = ("page_idx", "page_index")

# layout JSON 中可能出现的文本字段。
_TEXT_KEYS = (
    "text",
    "content",
    "markdown",
    "html",
    "title",
    "caption",
)

# layout JSON 中可能出现的 bbox 字段。
_BBOX_KEYS = ("bbox", "box", "region", "region_bbox")

_TEXT_BLOCK_TYPES = {
    "text",
    "paragraph_title",
}


@dataclass(frozen=True)
class _LayoutCandidate:
    """A text/geometry unit extracted from a MinerU layout JSON file."""

    page_no: int
    bbox: BBox
    normalized_text: str
    order: int


# ---------------------------------------------------------------------
# 公共入口函数：解析 MinerU zip
#
# 这个函数是 MinerUAdapterImpl 后面会调用的主要函数。
# 它接收 MinerU 返回的 zip 二进制内容，返回项目统一的 ParsedDocument。
# ---------------------------------------------------------------------
def parse_mineru_zip(
    zip_bytes: bytes,
    document_id: str,
    source_path: str | Path | None = None,
    title: str | None = None,
) -> ParsedDocument:
    """解析 MinerU 返回的结果 zip。

    参数：
        zip_bytes:
            MinerU 返回的 zip 文件内容。

        document_id:
            当前文档的业务 ID。
            这个 ID 应该由上层任务或数据库提前生成。

        source_path:
            原始 PDF 的路径。
            如果是远程 PDF，可以传入 URL 字符串。

        title:
            文档标题。
            如果不传，parser 会尝试从 Markdown 中推断标题。

    返回：
        ParsedDocument:
            项目内部统一的文档模型。

    异常：
        MinerUResultError:
            zip 为空、zip 损坏、full.md 缺失、Markdown 内容为空。
    """

    # 简单防御检查。
    # 空的 zip_bytes 不可能是合法结果。
    if not zip_bytes:
        raise MinerUResultError("MinerU result zip is empty")

    # document_id 是后续数据溯源的关键字段，不允许为空。
    if not document_id.strip():
        raise ValueError("document_id must not be empty")

    try:
        # MinerU 返回的是 bytes，先包装成 BytesIO。
        # zipfile.ZipFile 需要文件对象或文件路径。
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zip_file:
            # 在 zip 中寻找 full.md。
            # MinerU 的 zip 可能包含很多文件，例如图片、JSON、Markdown。
            markdown_member = _find_markdown_member(zip_file.namelist())

            # 读取 full.md 的原始二进制内容。
            markdown_bytes = zip_file.read(markdown_member)

            # layout JSON 是可选的。不同 MinerU 版本可能缺少该文件，
            # 或者使用 layout.json / middle.json 等不同命名。
            layout_payloads = _read_layout_payloads(zip_file)

    except zipfile.BadZipFile as error:
        # MinerU 返回的内容不是合法 zip 文件。
        # 这里包装成项目统一异常，避免上层直接依赖 zipfile 异常。
        raise MinerUResultError("MinerU result is not a valid zip file") from error

    try:
        # MinerU 输出的 Markdown 一般是 UTF-8。
        # utf-8-sig 会自动去掉可能的 BOM 头。
        markdown_text = markdown_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        # 如果编码异常，也统一转成 MinerUResultError。
        raise MinerUResultError("MinerU Markdown result is not valid UTF-8") from error

    # 把 Markdown 转成核心 ParsedDocument。
    return parse_mineru_markdown(
        markdown=markdown_text,
        document_id=document_id,
        source_path=source_path,
        title=title,
        source_member=markdown_member,
        layout_payloads=layout_payloads,
    )


def parse_mineru_middle_json(
    payload: dict[str, Any],
    source_path: str | Path | None = None,
    title: str | None = None,
    document_id: str | None = None,
) -> ParsedDocument:
    """Parse a local MinerU ``middle_json`` payload into ``ParsedDocument``.

    This path deliberately does not rebuild Markdown and then look for a
    matching layout block.  Each source JSON block is used in source order,
    so repeated texts keep their own page and bbox provenance.
    """

    pages_payload = payload.get("pages")
    if not isinstance(pages_payload, list) or not pages_payload:
        raise MinerUResultError("MinerU middle JSON has no pages")

    layout_pages = _pages_from_docvortex_layout(payload)
    block_document_id = (
        document_id if document_id is not None else _source_document_id(source_path)
    )
    blocks: list[Block] = []
    inferred_title: str | None = None
    current_section: str | None = None
    block_counter = 1

    for page_payload in pages_payload:
        if not isinstance(page_payload, dict):
            continue
        raw_page_no = page_payload.get("page_idx")
        if not isinstance(raw_page_no, int) or raw_page_no < 0:
            raise MinerUResultError(
                "MinerU middle JSON page has an invalid page_idx"
            )
        page_no = raw_page_no + 1

        page_blocks = page_payload.get("blocks")
        if not isinstance(page_blocks, list):
            continue

        for block_payload in page_blocks:
            if not isinstance(block_payload, dict):
                continue

            block_type = block_payload.get("type")
            if block_type not in _TEXT_BLOCK_TYPES:
                if (
                    block_type == "doc_title"
                    and inferred_title is None
                    and title is None
                ):
                    candidate_title = _text_from_block_payload(block_payload)
                    if candidate_title:
                        inferred_title = candidate_title
                continue

            text = _text_from_block_payload(block_payload)
            if not text:
                continue

            normalized_bbox = _bbox_from_docvortex_block(
                block_payload=block_payload,
                page_no=page_no,
                layout_pages=layout_pages,
            )

            if block_type == "paragraph_title":
                internal_block_type = "heading"
                current_section = text
            else:
                internal_block_type = "text"

            block = Block(
                block_id=(
                    f"{block_document_id}-page-{page_no}-block-"
                    f"{block_counter:04d}"
                ),
                page_no=page_no,
                text=text,
                block_type=internal_block_type,
                section=current_section,
                bbox=normalized_bbox,
                metadata={
                    "parser": "mineru",
                    "parser_strategy": "middle_json_v1",
                    "source_page_idx": raw_page_no,
                    "source_block_index": block_payload.get("index"),
                },
            )
            blocks.append(block)
            block_counter += 1

    if not blocks:
        raise MinerUResultError("MinerU middle JSON contains no usable text blocks")

    if title is not None:
        final_title = title
    elif inferred_title is not None:
        final_title = inferred_title
    else:
        final_title = _infer_title(blocks)

    normalized_source_path = str(source_path) if source_path is not None else ""
    return ParsedDocument(
        document_id=block_document_id,
        source_path=normalized_source_path,
        title=final_title,
        pages=layout_pages,
        blocks=blocks,
    )


def parse_mineru_middle_json_file(
    json_path: Path,
    title: str | None = None,
    document_id: str | None = None,
) -> ParsedDocument:
    """Parse a MinerU ``middle_json`` file produced by ``mineru-kit parse``."""

    if not json_path.is_file():
        raise FileNotFoundError(f"MinerU middle JSON does not exist: {json_path}")

    try:
        payload = json.loads(json_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise MinerUResultError(
            "MinerU middle JSON is not valid UTF-8 JSON"
        ) from error

    if not isinstance(payload, dict):
        raise MinerUResultError("MinerU middle JSON root must be an object")

    return parse_mineru_middle_json(
        payload=payload,
        source_path=json_path,
        title=title,
        document_id=document_id,
    )


def _source_document_id(source_path: str | Path | None) -> str:
    if source_path is None:
        return hashlib.sha256(b"").hexdigest()
    path = Path(source_path)
    try:
        content = path.read_bytes()
    except OSError:
        content = str(path).encode("utf-8")
    return hashlib.sha256(content).hexdigest()


def _text_from_block_payload(block_payload: dict[str, Any]) -> str:
    content = block_payload.get("content")
    if not isinstance(content, list):
        return ""

    text_parts = [
        item.get("content")
        for item in content
        if isinstance(item, dict)
        and item.get("type") == "text"
        and isinstance(item.get("content"), str)
    ]
    return "\n".join(part.strip() for part in text_parts if part.strip())


def _pages_from_docvortex_layout(payload: dict[str, Any]) -> list[Page]:
    extensions = payload.get("extensions")
    if not isinstance(extensions, dict):
        return []
    layout = extensions.get("docvortex_layout")
    if not isinstance(layout, dict):
        return []
    pages_payload = layout.get("pages")
    if not isinstance(pages_payload, list):
        return []

    pages_by_idx: dict[int, Page] = {}
    for page_payload in pages_payload:
        if not isinstance(page_payload, dict):
            continue
        raw_page_idx = page_payload.get("page_idx")
        width = _positive_number(page_payload.get("width_pt"))
        height = _positive_number(page_payload.get("height_pt"))
        if not isinstance(raw_page_idx, int) or raw_page_idx < 0:
            continue
        if width is None or height is None:
            continue
        pages_by_idx[raw_page_idx] = Page(
            page_no=raw_page_idx + 1,
            width=width,
            height=height,
        )
    return sorted(pages_by_idx.values(), key=lambda page: page.page_no)


def _bbox_from_docvortex_block(
    *,
    block_payload: dict[str, Any],
    page_no: int,
    layout_pages: list[Page],
) -> BBox | None:
    raw_bbox = block_payload.get("bbox")
    if not isinstance(raw_bbox, (list, tuple)) or len(raw_bbox) != 4:
        return None

    x0, y0, x1, y1 = (
        _finite_number(value) for value in raw_bbox
    )
    if None in (x0, y0, x1, y1):
        return None

    page = next(
        (candidate for candidate in layout_pages if candidate.page_no == page_no),
        None,
    )
    if page is None or page.width is None or page.height is None:
        return None

    return BBox(
        x0=float(x0) * page.width,
        x1=float(x1) * page.width,
        y0=float(y0) * page.height,
        y1=float(y1) * page.height,
    )


# ---------------------------------------------------------------------
# 公共函数：解析 Markdown
#
# 这个函数单独暴露出来，是为了方便测试。
# 你可以在没有 zip 文件的情况下直接测试 Markdown -> ParsedDocument。
# ---------------------------------------------------------------------
def parse_mineru_markdown(
    markdown: str,
    document_id: str,
    source_path: str | Path | None = None,
    title: str | None = None,
    source_member: str = "full.md",
    layout_payloads: list[tuple[str, Any]] | None = None,
) -> ParsedDocument:
    """把 MinerU 输出的 Markdown 解析成 ParsedDocument。

    参数：
        markdown:
            MinerU 输出的 full.md 内容。

        document_id:
            当前文档 ID。

        source_path:
            原始 PDF 路径或 URL。

        title:
            文档标题。如果不传，会尝试自动推断。

        source_member:
            Markdown 在 zip 中的文件路径。
            默认是 full.md。

    返回：
        ParsedDocument。
    """

    # document_id 不允许为空。
    if not document_id.strip():
        raise ValueError("document_id must not be empty")

    # 统一换行符，避免 Windows 的 CRLF 和 Unix 的 LF 混合。
    normalized_markdown = markdown.replace("\r\n", "\n").replace("\r", "\n")

    # 如果 Markdown 没有任何有效文本，直接抛出结果异常。
    if not normalized_markdown.strip():
        raise MinerUResultError("MinerU Markdown result is empty")

    # 把 Markdown 拆成多个 Block。
    # 这里的 Block 是项目核心模型，不是 MinerU 原始模型。
    blocks = _markdown_to_blocks(
        markdown=normalized_markdown,
        document_id=document_id,
        source_member=source_member,
    )

    # 如果解析后没有任何 Block，说明结果不可用。
    # 例如 full.md 存在，但内容全部是空白字符。
    if not blocks:
        raise MinerUResultError("MinerU Markdown result does not contain usable blocks")

    # 如果 zip 中携带 layout JSON，就在这里补齐页码、bbox 和页面尺寸。
    layout_index = _LayoutIndex.from_payloads(layout_payloads or [])
    blocks = _attach_layout_geometry(
        blocks=blocks,
        layout_index=layout_index,
    )

    # 如果调用方没有传标题，就尝试从 Block 中推断标题。
    inferred_title = title if title is not None else _infer_title(blocks)

    # 优先使用 layout JSON 中的页面尺寸；没有时保持旧逻辑的一个逻辑 Page。
    pages = layout_index.pages
    if not pages:
        page = Page(
            page_no=1,
            width=None,
            height=None,
        )
        pages = [page]

    # ParsedDocument.source_path 是字符串类型。
    # 这里把 Path 或 URL 统一转成字符串。
    normalized_source_path = str(source_path) if source_path is not None else ""

    # 组装项目内部统一的文档模型。
    return ParsedDocument(
        document_id=document_id,
        source_path=normalized_source_path,
        title=inferred_title,
        pages=pages,
        blocks=blocks,
    )


# ---------------------------------------------------------------------
# 私有函数：在 zip 中查找 full.md
# ---------------------------------------------------------------------
def _find_markdown_member(zip_member_names: list[str]) -> str:
    """在 MinerU zip 中查找 full.md。

    MinerU 的 zip 结构可能因为版本不同而略有差异。
    为了更稳，这里支持两种情况：

    1. full.md 位于 zip 根目录；
       例如：
           full.md

    2. full.md 位于某个子目录；
       例如：
           output/full.md

    参数：
        zip_member_names:
            zip 中所有文件的路径列表。

    返回：
        full.md 在 zip 中的路径。

    异常：
        MinerUResultError:
            zip 中找不到 full.md。
    """

    # 保存所有候选 Markdown 文件。
    candidates: list[str] = []

    for member_name in zip_member_names:
        # 统一路径分隔符。
        # 有些 zip 在 Windows 或不同工具里可能使用反斜杠。
        normalized_name = member_name.replace("\\", "/").lstrip("/")

        # 只要文件名以 full.md 结尾就认为是候选。
        # 这样可以兼容 full.md 和 output/full.md。
        if normalized_name.endswith("full.md"):
            candidates.append(normalized_name)

    # 如果找不到 full.md，说明结果 zip 不符合当前 parser 的要求。
    if not candidates:
        raise MinerUResultError("MinerU result zip does not contain full.md")

    # 如果存在根目录下的 full.md，优先使用它。
    if "full.md" in candidates:
        return "full.md"

    # 否则选择路径层级最浅、名字最短的候选。
    # 这样更接近根目录，通常也更可能是主 Markdown 文件。
    return sorted(
        candidates,
        key=lambda name: (name.count("/"), len(name), name),
    )[0]


def _read_layout_payloads(zip_file: zipfile.ZipFile) -> list[tuple[str, Any]]:
    """读取 zip 中可用的 layout/middle JSON，无效文件会被安全忽略。"""

    payloads: list[tuple[str, Any]] = []

    for member_name in _find_layout_members(zip_file.namelist()):
        try:
            payload = json.loads(zip_file.read(member_name).decode("utf-8-sig"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue

        payloads.append((member_name, payload))

    return payloads


def _find_layout_members(zip_member_names: list[str]) -> list[str]:
    """查找 layout JSON 候选；根目录和 layout.json 优先。"""

    candidates: list[str] = []

    for member_name in zip_member_names:
        normalized_name = member_name.replace("\\", "/").lstrip("/")

        if any(normalized_name.endswith(suffix) for suffix in _LAYOUT_MEMBER_SUFFIXES):
            candidates.append(normalized_name)

    return sorted(
        candidates,
        key=lambda name: (
            not name.endswith("layout.json"),
            name.count("/"),
            len(name),
            name,
        ),
    )


@dataclass(frozen=True)
class _LayoutIndex:
    """Normalized geometry candidates used to enrich Markdown blocks."""

    candidates: list[_LayoutCandidate]
    pages: list[Page]

    @classmethod
    def from_payloads(cls, payloads: list[tuple[str, Any]]) -> "_LayoutIndex":
        """Extract candidates from one or more JSON payloads."""

        candidates: list[_LayoutCandidate] = []
        pages: dict[int, Page] = {}
        order = 0

        for _, payload in payloads:
            payload_candidates, payload_pages = _extract_layout(payload)
            candidates.extend(payload_candidates)

            for page in payload_pages:
                existing = pages.get(page.page_no)
                if existing is None:
                    pages[page.page_no] = page
                elif (page.width is not None and existing.width is None) or (
                    page.height is not None and existing.height is None
                ):
                    pages[page.page_no] = Page(
                        page_no=page.page_no,
                        width=page.width if page.width is not None else existing.width,
                        height=page.height if page.height is not None else existing.height,
                    )

            order += len(payload_candidates)

        candidates.sort(key=lambda item: (item.page_no, item.order))
        return cls(
            candidates=candidates,
            pages=sorted(pages.values(), key=lambda page: page.page_no),
        )

    def match(self, text: str) -> tuple[_LayoutCandidate, float] | None:
        """Find the best layout candidate for a Markdown block."""

        normalized_text = _normalize_layout_text(text)
        if not normalized_text:
            return None

        best: tuple[_LayoutCandidate, float] | None = None

        for candidate in self.candidates:
            candidate_text = candidate.normalized_text
            if normalized_text == candidate_text:
                score = 1.0
            elif normalized_text in candidate_text:
                score = 0.92
            elif candidate_text in normalized_text:
                score = 0.88
            else:
                score = SequenceMatcher(
                    None,
                    normalized_text,
                    candidate_text,
                ).ratio()

            if score < 0.78:
                continue

            if best is None or score > best[1]:
                best = (candidate, score)

        return best


def _extract_layout(payload: Any) -> tuple[list[_LayoutCandidate], list[Page]]:
    """Extract geometry candidates and page dimensions from arbitrary layout JSON."""

    candidates: list[_LayoutCandidate] = []
    pages: dict[int, Page] = {}
    order = 0

    def visit(node: Any, *, page_no: int | None) -> None:
        nonlocal order

        if isinstance(node, list):
            for item in node:
                visit(item, page_no=page_no)
            return

        if not isinstance(node, dict):
            return

        current_page_no = _page_number_from_dict(node) or page_no
        page = _page_from_dict(node, current_page_no)
        if page is not None and page.page_no not in pages:
            pages[page.page_no] = page

        bbox = _bbox_from_dict(node)
        if bbox is not None:
            text = _text_from_dict(node)
            normalized_text = _normalize_layout_text(text)

            if normalized_text:
                candidates.append(
                    _LayoutCandidate(
                        page_no=current_page_no or 1,
                        bbox=bbox,
                        normalized_text=normalized_text,
                        order=order,
                    )
                )
                order += 1

        for value in node.values():
            if isinstance(value, (dict, list)):
                visit(value, page_no=current_page_no)

    visit(payload, page_no=None)
    return candidates, list(pages.values())


def _page_number_from_dict(node: dict[str, Any]) -> int | None:
    """Read an explicit one-based page number, preferring page_no/page_number."""

    for key in _PAGE_NUMBER_KEYS:
        value = node.get(key)
        if isinstance(value, int) and value > 0:
            return value

    for key in _PAGE_INDEX_KEYS:
        value = node.get(key)
        if isinstance(value, int) and value >= 0:
            return value + 1

    return None


def _page_from_dict(node: dict[str, Any], page_no: int | None) -> Page | None:
    """Read page dimensions when they appear on a page-level object."""

    if page_no is None:
        return None

    width = _positive_number(node.get("width"))
    height = _positive_number(node.get("height"))

    if width is None or height is None:
        page_size = node.get("page_size")
        if isinstance(page_size, dict):
            width = width or _positive_number(page_size.get("width"))
            height = height or _positive_number(page_size.get("height"))
        elif isinstance(page_size, list) and len(page_size) >= 2:
            width = width or _positive_number(page_size[0])
            height = height or _positive_number(page_size[1])

    if width is None or height is None:
        return None

    return Page(page_no=page_no, width=width, height=height)


def _bbox_from_dict(node: dict[str, Any]) -> BBox | None:
    """Normalize common MinerU bbox representations."""

    for key in _BBOX_KEYS:
        raw_bbox = node.get(key)
        if not isinstance(raw_bbox, (list, tuple, dict)):
            continue

        if isinstance(raw_bbox, dict):
            x0 = _finite_number(raw_bbox.get("x0"))
            y0 = _finite_number(raw_bbox.get("y0"))
            x1 = _finite_number(raw_bbox.get("x1"))
            y1 = _finite_number(raw_bbox.get("y1"))
        elif len(raw_bbox) >= 4:
            x0 = _finite_number(raw_bbox[0])
            y0 = _finite_number(raw_bbox[1])
            x1 = _finite_number(raw_bbox[2])
            y1 = _finite_number(raw_bbox[3])
        else:
            continue

        if None in (x0, y0, x1, y1):
            continue

        assert x0 is not None
        assert y0 is not None
        assert x1 is not None
        assert y1 is not None

        if x1 < x0 or y1 < y0:
            continue

        return BBox(x0=x0, y0=y0, x1=x1, y1=y1)

    return None


def _text_from_dict(node: dict[str, Any]) -> str:
    """Collect scalar text from a layout node and its nested spans/lines."""

    pieces: list[str] = []

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                if key in _TEXT_KEYS and isinstance(child, str):
                    pieces.append(child)
                elif isinstance(child, (dict, list)):
                    visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(node)
    return "\n".join(piece.strip() for piece in pieces if piece.strip())


def _normalize_layout_text(value: str) -> str:
    """Normalize Markdown/layout text for provenance matching."""

    text = value.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"!\[([^\]]*)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[#*_`>|~]+", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip().casefold()


def _positive_number(value: Any) -> float | None:
    number = _finite_number(value)
    return number if number is not None and number > 0 else None


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _attach_layout_geometry(
    *,
    blocks: list[Block],
    layout_index: _LayoutIndex,
) -> list[Block]:
    """Attach page_no/bbox to Markdown blocks using layout JSON evidence."""

    if not layout_index.candidates:
        return blocks

    enriched_blocks: list[Block] = []

    for block in blocks:
        match = layout_index.match(block.text)
        if match is None:
            enriched_blocks.append(block)
            continue

        candidate, score = match
        metadata = dict(block.metadata)
        metadata.update(
            {
                "bbox_source": "mineru_layout_json",
                "layout_match_score": round(score, 6),
                "layout_page_no": candidate.page_no,
            }
        )
        enriched_blocks.append(
            replace(
                block,
                page_no=candidate.page_no,
                bbox=candidate.bbox,
                block_id=_replace_page_in_block_id(block.block_id, candidate.page_no),
                metadata=metadata,
            )
        )

    return enriched_blocks


def _replace_page_in_block_id(block_id: str, page_no: int) -> str:
    """Keep block IDs aligned with the resolved page number."""

    return re.sub(r"-page-\d+-block-", f"-page-{page_no}-block-", block_id)


# ---------------------------------------------------------------------
# 私有函数：把 Markdown 文本拆成多个 Block
# ---------------------------------------------------------------------
def _markdown_to_blocks(
    markdown: str,
    document_id: str,
    source_member: str,
) -> list[Block]:
    """把 Markdown 拆成项目内部 Block 列表。

    当前拆分策略：

    1. Markdown 标题单独作为一个 Block；
    2. 普通连续文本合并为一个 Block；
    3. 空行用于结束一个文本 Block；
    4. 代码块整体作为一个 Block；
    5. 每个公共公共公共公共 Block 会记录：
       - block_id
       - page_no
       - text
       - block_type
       - section
       - metadata

    注意：
        这一版不解析 bbox。
        bbox 字段暂时保持 None。
        后续解析 layout.json 时可以补充。
    """

    # 存放最终生成的 Block。
    blocks: list[Block] = []

    # 当前未结束的普通文本行。
    # 空行会触发 flush，把这些行合并成一个 Block。
    current_lines: list[str] = []

    # 当前文本所属的章节。
    # 例如遇到 "## Methods" 后，后续文本的 section 就是 "Methods"。
    current_section: str | None = None

    # 是否正在处理 Markdown 代码块。
    # 例如：
    # ```python
    # print("hello")
    # ```
    in_code_block = False

    # Block 编号。
    # 使用四位数，例如 0001、0002，方便排序和阅读。
    block_counter = 1

    def flush_current_lines() -> None:
        """把当前累积的普通文本行转换成一个 Block。

        这个函数会修改外部的 blocks、block_counter、current_lines。
        所以这里使用 nonlocal block_counter。
        """

        # Python 中嵌套函数修改外层变量需要声明 nonlocal。
        nonlocal block_counter

        # 如果当前没有累积任何文本，就不生成 Block。
        if not current_lines:
            return

        # 合并文本并去掉首尾空白。
        text = "\n".join(current_lines).strip()

        # 清空当前缓存，开始下一个 Block。
        current_lines.clear()

        # 如果合并后为空，说明只是空白行，不生成 Block。
        if not text:
            return

        # 根据文本内容推断 Block 类型。
        block_type = _infer_block_type(text)

        # 生成稳定、可读的 block_id。
        #
        # 格式：
        # {document_id}-page-1-block-{序号}
        #
        # 例如：
        # doc-0001-page-1-block-0001
        block_id = f"{document_id}-page-1-block-{block_counter:04d}"

        # 构建核心 Block。
        block = Block(
            block_id=block_id,
            page_no=1,
            text=text,
            block_type=block_type,
            section=current_section,
            bbox=None,
            metadata={
                # 标明这是 MinerU 解析结果。
                "parser": "mineru",
                # 标明当前解析策略，方便以后升级解析逻辑。
                "parser_strategy": "markdown_v1",
                # 标明这个 Block 内容来自 zip 中的哪个文件。
                "source_member": source_member,
            },
        )

        # 加入结果列表。
        blocks.append(block)

        # 增加编号。
        block_counter += 1

    # 逐行解析 Markdown。
    for raw_line in markdown.splitlines():
        # 去掉行尾空白，但保留行首缩进。
        # 代码块中的缩进可能有意义。
        line = raw_line.rstrip()

        # -------------------------------------------------------------
        # 处理代码块。
        # 代码块里的 # 不应该被当成 Markdown 标题。
        # -------------------------------------------------------------
        if line.startswith("```"):
            if not in_code_block:
                # 进入代码块前，先把之前的普通文本 flush 成 Block。
                flush_current_lines()

                # 标记进入代码块。
                in_code_block = True

                # 代码块第一行也放进 current_lines。
                current_lines.append(line)
            else:
                # 这是代码块结束行。
                current_lines.append(line)
                flush_current_lines()
                in_code_block = False

            # 处理完当前行，继续下一行。
            continue

        # 如果正在代码块中，所有内容都保留在当前 Block。
        if in_code_block:
            current_lines.append(line)
            continue

        # -------------------------------------------------------------
        # 空行：结束当前普通文本 Block。
        # -------------------------------------------------------------
        if not line.strip():
            flush_current_lines()
            continue

        # -------------------------------------------------------------
        # Markdown 标题。
        # -------------------------------------------------------------
        heading_match = _HEADING_PATTERN.match(line)
        if heading_match:
            # 标题前，先把之前累积的普通文本 flush。
            flush_current_lines()

            # 提取标题文本。
            heading_text = heading_match.group(2).strip()

            # 生成标题 Block。
            heading_block = Block(
                block_id=f"{document_id}-page-1-block-{block_counter:04d}",
                page_no=1,
                text=heading_text,
                block_type="heading",
                section=heading_text,
                bbox=None,
                metadata={
                    "parser": "mineru",
                    "parser_strategy": "markdown_v1",
                    "source_member": source_member,
                },
            )

            # 加入 Block 列表。
            blocks.append(heading_block)

            # 更新当前 section。
            # 后续普通文本都属于这个章节。
            current_section = heading_text

            # 更新 Block 编号。
            block_counter += 1

            # 当前标题处理完，继续下一行。
            continue

        # -------------------------------------------------------------
        # 普通文本、列表、表格、图片等。
        # 这里先把它们累积起来，遇到空行再统一 flush。
        # -------------------------------------------------------------
        current_lines.append(line)

    # 文件结束后，最后一个 Block 可能没有空行结尾。
    # 这里需要手动 flush。
    flush_current_lines()

    return blocks


# ---------------------------------------------------------------------
# 私有函数：推断 Block 类型
# ---------------------------------------------------------------------
def _infer_block_type(text: str) -> str:
    """根据 Markdown 文本内容推断 Block 类型。

    当前支持：

    - code   代码块
    - table  表格
    - list   列表
    - figure 图片
    - text   普通文本
    """

    # 如果文本以 Markdown 代码块标记开始，就认为是代码块。
    if text.startswith("```"):
        return "code"

    # 如果文本中包含 Markdown 表格行，就认为是表格。
    # 这个判断比较简单，但第一版够用。
    if any(_TABLE_PATTERN.match(line) for line in text.splitlines()):
        return "table"

    # 如果任意行是列表项，就认为是列表。
    if any(_LIST_PATTERN.match(line) for line in text.splitlines()):
        return "list"

    # 如果整个文本是单行图片，就认为是图片。
    if _IMAGE_PATTERN.match(text):
        return "figure"

    # 默认是普通文本。
    return "text"


# ---------------------------------------------------------------------
# 私有函数：推断文档标题
# ---------------------------------------------------------------------
def _infer_title(blocks: list[Block]) -> str | None:
    """从 Block 列表中推断文档标题。

    推断规则：

    1. 优先使用第一个 heading Block；
    2. 如果没有 heading，则使用第一个非空 Block 的第一行。

    这个标题只是用于展示和检索。
    后续如果抽取到更可靠的元数据标题，可以覆盖它。
    """

    # 先找第一个标题 Block。
    for block in blocks:
        if block.block_type == "heading":
            return block.text

    # 如果没有标题 Block，就用第一个 Block 的第一行。
    for block in blocks:
        if block.text.strip():
            first_line = block.text.strip().splitlines()[0]
            return first_line

    # 理论上不会到这里，因为调用方已经过滤了空 Block。
    return None
