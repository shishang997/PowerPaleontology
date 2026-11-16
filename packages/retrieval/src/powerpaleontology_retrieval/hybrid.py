from __future__ import annotations

from .base import (
    RetrievalRequest,
    RetrievalResult,
    Retriever,
    Reranker,
)
from .rerank import RRFReranker


class HybridRetriever:
    """先多路召回，再用 Reranker 合并重排。"""

    def __init__(
        self,
        *,
        semantic_retriever: Retriever,
        lexical_retriever: Retriever,
        reranker: Reranker | None = None,
        candidate_limit: int = 20,
    ) -> None:
        if candidate_limit <= 0:
            raise ValueError("candidate_limit must be greater than 0")

        self._semantic_retriever = semantic_retriever
        self._lexical_retriever = lexical_retriever
        self._reranker = reranker or RRFReranker()
        self.candidate_limit = candidate_limit

    def retrieve(self, request: RetrievalRequest) -> list[RetrievalResult]:
        if not request.query.strip():
            raise ValueError("query must not be empty")
        if request.limit <= 0:
            raise ValueError("limit must be greater than 0")

        candidate_request = RetrievalRequest(
            query=request.query,
            limit=self.candidate_limit,
            where=request.where,
        )
        semantic_candidates = self._semantic_retriever.retrieve(candidate_request)
        lexical_candidates = self._lexical_retriever.retrieve(candidate_request)

        return self._reranker.rerank(
            request=request,
            candidates_by_source={
                "semantic": semantic_candidates,
                "lexical": lexical_candidates,
            },
        )
