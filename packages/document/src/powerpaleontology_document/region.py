"""Markdown 正文区间选择。"""

from __future__ import annotations

from powerpaleontology_core import ParsedDocument

from .models import MarkdownRegion


_INTRODUCTION_HEADING = "introduction"
_REFERENCE_HEADINGS = {"references", "reference"}
_SYSTEMATIC_KEYWORDS = (
    "systematic palaeontology",
    "systematic paleontology",
    "systematics",
    "taxonomy",
    "taxonomic",
)

_CHUNKABLE_BLOCK_TYPES = {
    "heading",
    "table",
    "text",
    "list",
    "code",
}


def _normalize_heading(text: str) -> str:
    return " ".join(text.split()).lower()


def select_body_region(document: ParsedDocument) -> MarkdownRegion:
    """从 ParsedDocument 的 block 序列中选择正文区间。"""

    heading_positions = [
        (index, _normalize_heading(block.text))
        for index, block in enumerate(document.blocks)
        if block.block_type == "heading"
    ]

    systematic_index = next(
        (
            index
            for index, heading_text in heading_positions
            if any(keyword in heading_text for keyword in _SYSTEMATIC_KEYWORDS)
        ),
        None,
    )

    if systematic_index is not None:
        reference_index = next(
            (
                index
                for index, heading_text in heading_positions
                if index > systematic_index
                and heading_text in _REFERENCE_HEADINGS
            ),
            None,
        )
        if reference_index is None:
            raise ValueError(
                "Markdown body region is invalid: missing References heading"
            )

        start_index = systematic_index + 1
    else:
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

        start_index = next(
            (
                index
                for index, _ in heading_positions
                if index > introduction_index
            ),
            None,
        )
        if start_index is None:
            raise ValueError(
                "Markdown body region is invalid: "
                "missing heading after Introduction"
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

    if start_index >= reference_index:
        raise ValueError(
            "Markdown body region is invalid: "
            "no content heading between Introduction and References"
        )

    region_blocks = document.blocks[start_index:reference_index]
    if not any(
        block.block_type in _CHUNKABLE_BLOCK_TYPES for block in region_blocks
    ):
        raise ValueError(
            "Markdown body region is invalid: no chunkable blocks"
        )

    region_text = "\n\n".join(block.text for block in region_blocks)
    prefix_text = "\n\n".join(
        block.text for block in document.blocks[:start_index]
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
