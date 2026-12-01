"""单 block Chunker。

每个内容 block 只生成一个 Chunk：

- ``heading``、``table``、``text``、``list``、``code`` block 各输出一个 Chunk；
- ``figure`` block 不输出 Chunk，也不进入检索与抽取输入；
- 不合并相邻 block，不按最大长度二次切分；
- ``heading`` Chunk 的 ``section`` 与 ``text`` 完全相同；
- 非 heading Chunk 的初始 ``section`` 来自最近前置 heading。
"""
from __future__ import annotations

from powerpaleontology_core import Chunk, ChunkPageSpan, ParsedDocument


_CHUNKABLE_BLOCK_TYPES = {
    "heading",
    "table",
    "text",
    "list",
    "code",
}


class SingleBlockChunker:
    """按 Block 边界生成 Chunk 的 Chunker。"""

    def chunk_document(self, document: ParsedDocument) -> list[Chunk]:
        """把解析文档中的每个内容 block 转换为一个独立 Chunk。

        参数：
            document: MinerU 解析后的文档。

        返回：
            按阅读顺序编号的 Chunk 列表；每个 Chunk 的 ``block_ids`` 只包含一个 block id。

        异常：
            ValueError:
                document_id 无效，或文档中没有可分块的内容 block。
        """

        if not document.document_id.strip():
            raise ValueError("document_id must not be empty")

        chunks: list[Chunk] = []
        chunk_counter = 1
        current_section: str | None = None

        for block in document.blocks:
            if block.block_type not in _CHUNKABLE_BLOCK_TYPES:
                continue

            if block.block_type == "heading":
                current_section = block.text
                section = block.text
            else:
                section = current_section

            chunks.append(
                Chunk(
                    chunk_id=f"{document.document_id}-chunk-{chunk_counter:04d}",
                    document_id=document.document_id,
                    page_no=block.page_no,
                    block_ids=[block.block_id],
                    text=block.text,
                    section=section,
                    bbox=block.bbox,
                    page_spans=[
                        ChunkPageSpan(
                            page_no=block.page_no,
                            bbox=block.bbox,
                        )
                    ],
                )
            )
            chunk_counter += 1

        if not chunks:
            raise ValueError("ParsedDocument does not contain chunkable blocks")

        return chunks
