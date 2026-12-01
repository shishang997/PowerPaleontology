"""Markdown 正文区间选择。

从解析后的 Markdown block 序列中选择论文正文区间：

- 区间从第一个规范化后等于 ``introduction`` 的 heading 的下一个 heading 开始；
- 区间在第一个规范化后等于 ``references`` / ``reference`` 的 heading 前结束；
- 两个边界 heading 本身不进入区间，区间内保留全部 block 类型；
- ``figure`` block 保留在区间选择结果中，由后续 chunk 生成阶段跳过。

``start_char`` / ``end_char`` 是区间在规范化全文中的左闭右开字符下标；
规范化全文指按阅读顺序用空行连接全部 block 文本所得的文本。
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from powerpaleontology_core import ParsedDocument


_INTRODUCTION_HEADING = "introduction"
_REFERENCE_HEADINGS = {"references", "reference"}

_CHUNKABLE_BLOCK_TYPES = {
    "heading",
    "table",
    "text",
    "list",
    "code",
}


class MarkdownRegion(BaseModel):
    """选定的 Markdown 正文区间。"""

    model_config = ConfigDict(frozen=True)

    document_id: str
    source_path: str
    start_char: int
    end_char: int
    text: str
    block_ids: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def _normalize_heading(text: str) -> str:
    return " ".join(text.split()).lower()


def select_body_region(document: ParsedDocument) -> MarkdownRegion:
    """从 ParsedDocument 的 block 序列中选择正文区间。

    区间缺失或区间内没有可生成 chunk 的 block 时抛出 ``ValueError``，
    不得回退到全文。
    """
    heading_positions = [
        (index, _normalize_heading(block.text))
        for index, block in enumerate(document.blocks)
        if block.block_type == "heading"
    ]

    introduction_index = next(
        (
            index
            for index, heading_text in heading_positions
            if heading_text == _INTRODUCTION_HEADING
        ),
        None,
    )
    if introduction_index is None:
        raise ValueError(
            "Markdown body region is invalid: missing Introduction heading"
        )

    reference_index = next(
        (
            index
            for index, heading_text in heading_positions
            if index > introduction_index
            and heading_text in _REFERENCE_HEADINGS
        ),
        None,
    )
    if reference_index is None:
        raise ValueError(
            "Markdown body region is invalid: missing References heading"
        )

    region_blocks = document.blocks[introduction_index + 1 : reference_index]
    if not any(
        block.block_type in _CHUNKABLE_BLOCK_TYPES for block in region_blocks
    ):
        raise ValueError(
            "Markdown body region is invalid: no chunkable blocks"
        )

    region_text = "\n\n".join(block.text for block in region_blocks)
    prefix_text = "\n\n".join(
        block.text for block in document.blocks[: introduction_index + 1]
    )
    start_char = len(prefix_text) + len("\n\n")
    end_char = start_char + len(region_text)

    return MarkdownRegion(
        document_id=document.document_id,
        source_path=document.source_path,
        start_char=start_char,
        end_char=end_char,
        text=region_text,
        block_ids=tuple(block.block_id for block in region_blocks),
    )
