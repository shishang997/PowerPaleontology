from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from powerpaleontology_core import Chunk


@dataclass(frozen=True)
class VectorSearchResult:
    """一次向量检索命中的结果。"""

    chunk_id: str
    document_id: str
    page_no: int
    block_ids: tuple[str, ...]
    section: str | None
    embedding_model: str
    text: str
    distance: float
    score: float
    metadata: dict[str, Any]


@runtime_checkable
class VectorStore(Protocol):
    """向量存储的统一接口。"""

    def create_collection(self) -> None:
        """创建或打开当前配置的 collection。"""
        ...

    def upsert_chunks(
        self,
        chunks: Sequence[Chunk],
        vectors: Sequence[Sequence[float]],
        embedding_model: str,
    ) -> list[str]:
        """写入或更新 chunk 向量，并返回 chunk_id。"""
        ...

    def search(
        self,
        query_vector: Sequence[float],
        limit: int = 10,
        where: dict[str, Any] | None = None,
    ) -> list[VectorSearchResult]:
        """按向量检索相似 chunk。"""
        ...

    def delete_document(self, document_id: str) -> None:
        """删除一个 document 的全部向量。"""
        ...

    def delete_chunks(self, chunk_ids: Sequence[str]) -> None:
        """删除指定 chunk_id 的向量。"""
        ...
