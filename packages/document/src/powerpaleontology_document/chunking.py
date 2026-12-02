from __future__ import annotations

from dataclasses import replace
from typing import Any

from powerpaleontology_chunking import SingleBlockChunker
from powerpaleontology_core import Chunk, ParsedDocument

from .models import MarkdownRegion
from .provenance import bbox_payload, page_span_payload


def build_chunks(
    document: ParsedDocument,
    region: MarkdownRegion,
) -> tuple[list[Chunk], list[dict[str, Any]]]:
    """把正文区间中的每个 block 转换为一个 chunk。"""

    region_block_ids = set(region.block_ids)
    region_blocks = [
        block for block in document.blocks if block.block_id in region_block_ids
    ]
    region_document = replace(document, blocks=region_blocks)
    chunks = SingleBlockChunker().chunk_document(region_document)
    return chunks, serialize_chunks(region_document, chunks)


def serialize_chunks(
    document: ParsedDocument,
    chunks: list[Chunk] | tuple[Chunk, ...],
) -> list[dict[str, Any]]:
    """把正文区间的 chunk 序列化为通用抽取输入。"""

    block_types = {
        block.block_id: block.block_type
        for block in document.blocks
    }

    chunk_items: list[dict[str, Any]] = []
    for chunk_seq, chunk in enumerate(chunks):
        if len(chunk.block_ids) != 1:
            raise ValueError(
                f"chunk {chunk.chunk_id} must reference exactly one block"
            )

        block_type = block_types.get(chunk.block_ids[0])
        if block_type is None:
            raise ValueError(
                f"chunk {chunk.chunk_id} references unknown block: "
                f"{chunk.block_ids[0]}"
            )

        chunk_items.append(
            {
                "chunk_id": chunk.chunk_id,
                "document_id": chunk.document_id,
                "chunk_seq": chunk_seq,
                "page_no": chunk.page_no,
                "block_ids": list(chunk.block_ids),
                "block_type": block_type,
                "section": chunk.section,
                "text": chunk.text,
                "bbox": bbox_payload(chunk.bbox),
                "page_spans": [
                    page_span_payload(span) for span in chunk.page_spans
                ],
            }
        )

    return chunk_items
