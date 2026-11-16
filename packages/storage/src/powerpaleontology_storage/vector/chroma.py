from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from powerpaleontology_core import Chunk

from ..base import VectorSearchResult
from ..config import StorageConfig
from ..exceptions import VectorDimensionMismatchError, VectorStoreError


class ChromaVectorStore:
    """基于 chromadb.PersistentClient 的向量存储实现。"""

    def __init__(self, config: StorageConfig | None = None) -> None:
        self.config = config or StorageConfig()
        self._client = None
        self._collection = None

    def create_collection(self) -> None:
        import chromadb

        try:
            self.config.persist_directory.mkdir(parents=True, exist_ok=True)
            self._client = chromadb.PersistentClient(
                path=str(self.config.persist_directory)
            )
            self._collection = self._client.get_or_create_collection(
                name=self.config.collection_name,
                metadata={
                    "hnsw:space": self.config.hnsw_space,
                    "embedding_dimension": self.config.embedding_dimension,
                },
            )
            self._validate_existing_dimension()
        except Exception as error:
            if isinstance(error, VectorDimensionMismatchError):
                raise
            raise VectorStoreError(
                f"Failed to create or open Chroma collection: {error}"
            ) from error

    def upsert_chunks(
        self,
        chunks: Sequence[Chunk],
        vectors: Sequence[Sequence[float]],
        embedding_model: str,
        metadata_extra: dict[str, Any] | None = None,
    ) -> list[str]:
        if not embedding_model.strip():
            raise VectorStoreError("embedding_model must not be empty")
        if len(chunks) != len(vectors):
            raise VectorStoreError("chunks and vectors must have the same length")
        if not chunks:
            return []

        ids: list[str] = []
        metadatas: list[dict[str, Any]] = []
        documents: list[str] = []

        for chunk, vector in zip(chunks, vectors, strict=True):
            self._validate_vector(vector)
            ids.append(chunk.chunk_id)
            documents.append(chunk.text)
            metadatas.append(
                self._build_metadata(
                    chunk=chunk,
                    embedding_model=embedding_model,
                    extra=metadata_extra,
                )
            )

        collection = self._get_collection()
        try:
            for start in range(0, len(ids), self.config.batch_size):
                end = start + self.config.batch_size
                collection.upsert(
                    ids=ids[start:end],
                    embeddings=vectors[start:end],
                    documents=documents[start:end],
                    metadatas=metadatas[start:end],
                )
        except Exception as error:
            raise VectorStoreError(f"Chroma upsert failed: {error}") from error

        return ids

    def search(
        self,
        query_vector: Sequence[float],
        limit: int = 10,
        where: dict[str, Any] | None = None,
    ) -> list[VectorSearchResult]:
        if limit <= 0:
            raise VectorStoreError("limit must be greater than 0")
        self._validate_vector(query_vector)

        collection = self._get_collection()
        try:
            response = collection.query(
                query_embeddings=[query_vector],
                n_results=limit,
                where=where,
                include=["documents", "metadatas", "distances"],
            )
        except Exception as error:
            raise VectorStoreError(f"Chroma query failed: {error}") from error

        result_ids = self._first(response, "ids")
        result_documents = self._first(response, "documents")
        result_metadatas = self._first(response, "metadatas")
        result_distances = self._first(response, "distances")

        results: list[VectorSearchResult] = []
        for index, chunk_id in enumerate(result_ids):
            metadata = result_metadatas[index] or {}
            distance = float(result_distances[index])
            results.append(
                VectorSearchResult(
                    chunk_id=chunk_id,
                    document_id=str(metadata.get("document_id", "")),
                    page_no=int(metadata.get("page_no", 0)),
                    block_ids=self._parse_block_ids(metadata),
                    section=metadata.get("section"),
                    embedding_model=str(metadata.get("embedding_model", "")),
                    text=result_documents[index] or "",
                    distance=distance,
                    score=1.0 - distance,
                    metadata=dict(metadata),
                )
            )
        return results

    def delete_document(self, document_id: str) -> None:
        collection = self._get_collection()
        try:
            collection.delete(where={"document_id": document_id})
        except Exception as error:
            raise VectorStoreError(f"Chroma delete failed: {error}") from error

    def delete_chunks(self, chunk_ids: Sequence[str]) -> None:
        if not chunk_ids:
            return
        collection = self._get_collection()
        try:
            collection.delete(ids=list(chunk_ids))
        except Exception as error:
            raise VectorStoreError(f"Chroma delete failed: {error}") from error

    def count(self) -> int:
        return int(self._get_collection().count())

    def get_chunks(
        self,
        where: dict[str, Any] | None = None,
        limit: int | None = None,
    ) -> list[VectorSearchResult]:
        """读取 collection 中的 chunk，主要用于构建 BM25 索引。"""

        collection = self._get_collection()
        kwargs: dict[str, Any] = {}
        if where:
            kwargs["where"] = where
        if limit is not None:
            kwargs["limit"] = limit

        try:
            response = collection.get(
                include=["documents", "metadatas"],
                **kwargs,
            )
        except Exception as error:
            raise VectorStoreError(f"Chroma get failed: {error}") from error

        ids = response.get("ids") or []
        documents = response.get("documents") or []
        metadatas = response.get("metadatas") or []

        results: list[VectorSearchResult] = []
        for index, chunk_id in enumerate(ids):
            metadata = metadatas[index] or {}
            results.append(
                VectorSearchResult(
                    chunk_id=chunk_id,
                    document_id=str(metadata.get("document_id", "")),
                    page_no=int(metadata.get("page_no", 0)),
                    block_ids=self._parse_block_ids(metadata),
                    section=metadata.get("section"),
                    embedding_model=str(metadata.get("embedding_model", "")),
                    text=documents[index] or "",
                    distance=0.0,
                    score=0.0,
                    metadata=dict(metadata),
                )
            )
        return results

    def close(self) -> None:
        return None

    def __enter__(self) -> "ChromaVectorStore":
        self.create_collection()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()

    def _get_collection(self) -> Any:
        if self._collection is None:
            self.create_collection()
        return self._collection

    def _validate_existing_dimension(self) -> None:
        metadata = getattr(self._collection, "metadata", None) or {}
        stored_dimension = metadata.get("embedding_dimension")
        if stored_dimension is not None and int(stored_dimension) != (
            self.config.embedding_dimension
        ):
            raise VectorDimensionMismatchError(
                f"Chroma collection has dimension {stored_dimension}, "
                f"but config expects {self.config.embedding_dimension}"
            )

    def _validate_vector(self, vector: Sequence[float]) -> None:
        if not vector:
            raise VectorStoreError("vector must not be empty")
        if len(vector) != self.config.embedding_dimension:
            raise VectorDimensionMismatchError(
                f"Expected {self.config.embedding_dimension}-dimensional vector, "
                f"got {len(vector)}"
            )
        for value in vector:
            if not isinstance(value, (int, float)) or not math.isfinite(value):
                raise VectorStoreError("vector values must be finite numbers")

    @staticmethod
    def _build_metadata(
        chunk: Chunk,
        embedding_model: str,
        extra: dict[str, Any] | None,
    ) -> dict[str, Any]:
        metadata: dict[str, Any] = {
            "document_id": chunk.document_id,
            "page_no": chunk.page_no,
            "block_ids": ",".join(chunk.block_ids),
            "embedding_model": embedding_model,
        }
        if chunk.section is not None:
            metadata["section"] = chunk.section
        if extra:
            metadata.update(extra)
        return {
            key: value
            for key, value in metadata.items()
            if isinstance(value, (str, int, float, bool))
        }

    @staticmethod
    def _parse_block_ids(metadata: dict[str, Any]) -> tuple[str, ...]:
        raw = metadata.get("block_ids", "")
        if not raw:
            return ()
        return tuple(item for item in str(raw).split(",") if item)

    @staticmethod
    def _first(response: dict[str, Any], key: str) -> list[Any]:
        value = response.get(key)
        if not isinstance(value, list) or not value:
            return []
        return value[0]
