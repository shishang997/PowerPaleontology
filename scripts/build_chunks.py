from __future__ import annotations

from dataclasses import replace

from powerpaleontology_chunking import SingleBlockChunker
from powerpaleontology_core import Chunk, ParsedDocument
from powerpaleontology_extraction import MarkdownRegion, serialize_taxon_recognition_chunks


def build_chunks(
    document: ParsedDocument,
    region: MarkdownRegion,
) -> tuple[list[Chunk], list[dict]]:
    """把正文区间中的每个 block 转换为一个 chunk。"""

    region_block_ids = set(region.block_ids)
    region_blocks = [
        block for block in document.blocks if block.block_id in region_block_ids
    ]
    region_document = replace(document, blocks=region_blocks)
    chunks = SingleBlockChunker().chunk_document(region_document)
    chunk_items = serialize_taxon_recognition_chunks(region_document, chunks)
    return chunks, chunk_items
