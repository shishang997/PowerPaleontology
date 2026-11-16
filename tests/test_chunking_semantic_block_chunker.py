from __future__ import annotations

import pytest

from powerpaleontology_core import Block, ParsedDocument
from powerpaleontology_chunking import Chunker, ChunkingConfig, SemanticBlockChunker
from powerpaleontology_chunking.normalizer import normalize_blocks


def make_document(blocks: list[Block]) -> ParsedDocument:
    """构造一个用于单元测试的解析文档。"""

    return ParsedDocument(
        document_id="doc-0001",
        source_path="data/sample.pdf",
        title="Sample Document",
        blocks=blocks,
    )


def make_block(
    block_id: str,
    text: str,
    block_type: str = "text",
    section: str | None = None,
) -> Block:
    """构造一个用于单元测试的 Block。"""

    return Block(
        block_id=block_id,
        page_no=1,
        text=text,
        block_type=block_type,
        section=section,
    )


def test_semantic_chunker_satisfies_protocol():
    """默认分块器应该满足 Chunker 接口。"""

    chunker = SemanticBlockChunker()
    assert isinstance(chunker, Chunker)


def test_normalize_blocks_cleans_text_and_inherits_sections():
    """清理文本，并让普通 Block 继承最近的 section。"""

    blocks = [
        make_block("block-1", " Methods \n", "heading"),
        make_block("block-2", "  First  paragraph.  "),
        make_block("block-3", "Second paragraph.", section=" Other Section "),
    ]

    normalized = normalize_blocks(blocks)

    assert normalized[0].text == "Methods"
    assert normalized[0].section == "Methods"
    assert normalized[1].section == "Methods"
    assert normalized[2].section == "Other Section"


def test_chunk_document_merges_short_blocks_in_one_section():
    """同一 section 内的短 Block 应该合并为一个 Chunk。"""

    document = make_document(
        [
            make_block("heading-1", "Introduction", "heading"),
            make_block("text-1", "First sentence."),
            make_block("text-2", "Second sentence."),
        ]
    )

    chunks = SemanticBlockChunker().chunk_document(document)

    assert len(chunks) == 1
    assert chunks[0].chunk_id == "doc-0001-chunk-0001"
    assert chunks[0].section == "Introduction"
    assert chunks[0].block_ids == ["text-1", "text-2"]
    assert "First sentence." in chunks[0].text
    assert "Second sentence." in chunks[0].text


def test_chunk_document_splits_text_below_max_characters():
    """超长文本应该被切分成不超过配置上限的多个 Chunk。"""

    config = ChunkingConfig(
        max_chunk_characters=500,
        overlap_characters=50,
        min_chunk_characters=0,
    )
    document = make_document(
        [
            make_block(
                "text-1",
                "\n\n".join(f"Paragraph {index} " + "x" * 200 for index in range(4)),
            )
        ]
    )

    chunks = SemanticBlockChunker(config).chunk_document(document)

    assert len(chunks) > 1
    assert all(len(chunk.text) <= config.max_chunk_characters for chunk in chunks)
    assert all(chunk.block_ids == ["text-1"] for chunk in chunks)


def test_chunk_document_rejects_document_without_chunkable_blocks():
    """没有可分块正文时应该报出明确错误。"""

    document = make_document([make_block("empty-1", "   ")])

    with pytest.raises(ValueError, match="chunkable blocks"):
        SemanticBlockChunker().chunk_document(document)


def test_chunking_config_validates_character_limits():
    """无效的长度配置应该被提前拒绝。"""

    with pytest.raises(ValueError, match="greater than 0"):
        ChunkingConfig(max_chunk_characters=0)

    with pytest.raises(ValueError, match="smaller than"):
        ChunkingConfig(max_chunk_characters=100, overlap_characters=100)

    with pytest.raises(ValueError, match="greater than max_chunk_characters"):
        ChunkingConfig(
            max_chunk_characters=100,
            min_chunk_characters=101,
            overlap_characters=0,
        )
