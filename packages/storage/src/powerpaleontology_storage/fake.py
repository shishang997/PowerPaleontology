from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from powerpaleontology_core import Chunk

from .base import VectorSearchResult
from .exceptions import VectorStoreError


class FakeVectorStore:
    """不依赖外部数据库的 VectorStore 测试替身。"""

    def __init__(self) -> None:
        self.records: dict[str, tuple[Chunk, list[float], dict[str, Any]]] = {}

    def create_collection(self) -> None:
        return None

    def upsert_chunks(
        self,
        chunks: Sequence[Chunk],
        vectors: Sequence[Sequence[float]],
        embedding_model: str,
        metadata_extra: dict[str, Any] | None = None,
    ) -> list[str]:
        if len(chunks) != len(vectors):
            raise VectorStoreError("chunks and vectors must have the same length")

        for chunk, vector in zip(chunks, vectors, strict=True):
            metadata = {
                "document_id": chunk.document_id,
                "page_no": chunk.page_no,
                "embedding_model": embedding_model,
            }
            if chunk.section is not None:
                metadata["section"] = chunk.section
            if metadata_extra:
                metadata.update(metadata_extra)
            self.records[chunk.chunk_id] = (chunk, list(vector), metadata)
        return [chunk.chunk_id for chunk in chunks]

    def search(
        self,
        query_vector: Sequence[float],
        limit: int = 10,
        where: dict[str, Any] | None = None,
    ) -> list[VectorSearchResult]:
        if limit <= 0:
            raise VectorStoreError("limit must be greater than 0")

        def distance(record: tuple[Chunk, list[float], dict[str, Any]]) -> float:
            vector = record[1]
            return sum(
                (query - target) ** 2
                for query, target in zip(query_vector, vector, strict=False)
            ) ** 0.5

        filtered = list(self.records.values())
        if where:
            filtered = [
                record
                for record in filtered
                if all(record[2].get(key) == value for key, value in where.items())
            ]

        results = []
        for chunk, vector, metadata in sorted(filtered, key=distance)[:limit]:
            result_distance = distance((chunk, vector, metadata))
            results.append(
                VectorSearchResult(
                    chunk_id=chunk.chunk_id,
                    document_id=chunk.document_id,
                    page_no=chunk.page_no,
                    block_ids=tuple(chunk.block_ids),
                    section=chunk.section,
                    embedding_model=str(metadata.get("embedding_model", "")),
                    text=chunk.text,
                    distance=result_distance,
                    score=1.0 / (1.0 + result_distance),
                    metadata=metadata,
                )
            )
        return results

    def delete_document(self, document_id: str) -> None:
        self.records = {
            chunk_id: record
            for chunk_id, record in self.records.items()
            if record[0].document_id != document_id
        }

    def delete_chunks(self, chunk_ids: Sequence[str]) -> None:
        for chunk_id in chunk_ids:
            self.records.pop(chunk_id, None)

    def count(self) -> int:
        return len(self.records)
