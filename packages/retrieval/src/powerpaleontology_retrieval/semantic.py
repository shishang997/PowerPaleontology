from __future__ import annotations

from powerpaleontology_embedding_adapter import EmbeddingAdapter
from powerpaleontology_storage import VectorStore

from .base import RetrievalRequest, RetrievalResult


class SemanticRetriever:
    """基于 EmbeddingAdapter + VectorStore 的语义检索实现。"""

    def __init__(
        self,
        *,
        embedding_adapter: EmbeddingAdapter,
        vector_store: VectorStore,
    ) -> None:
        self._embedding_adapter = embedding_adapter
        self._vector_store = vector_store

    def retrieve(self, request: RetrievalRequest) -> list[RetrievalResult]:
        """把自然语言 query 转成向量，再从向量库召回证据。"""

        if not request.query.strip():
            raise ValueError("query must not be empty")

        if request.limit <= 0:
            raise ValueError("limit must be greater than 0")

        vectors = self._embedding_adapter.embed_texts([request.query])
        if not vectors:
            raise ValueError("embedding adapter returned no vectors")

        vector_results = self._vector_store.search(
            query_vector=vectors[0],
            limit=request.limit,
            where=request.where,
        )

        return [
            RetrievalResult(
                chunk_id=result.chunk_id,
                document_id=result.document_id,
                page_no=result.page_no,
                block_ids=result.block_ids,
                section=result.section,
                text=result.text,
                score=result.score,
                distance=result.distance,
                embedding_model=result.embedding_model,
                metadata=result.metadata,
            )
            for result in vector_results
        ]
