from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence

from .base import RetrievalRequest, RetrievalResult


class RRFReranker:
    """基于 Reciprocal Rank Fusion 的 rerank 实现。"""

    def __init__(
        self,
        *,
        k: int = 60,
        source_weights: Mapping[str, float] | None = None,
    ) -> None:
        if k <= 0:
            raise ValueError("k must be greater than 0")
        if source_weights:
            if any(weight < 0 for weight in source_weights.values()):
                raise ValueError("source weights must not be negative")

        self.k = k
        self.source_weights = dict(source_weights or {})

    def rerank(
        self,
        request: RetrievalRequest,
        candidates_by_source: Mapping[str, Sequence[RetrievalResult]],
    ) -> list[RetrievalResult]:
        if request.limit <= 0:
            raise ValueError("limit must be greater than 0")

        candidates: dict[str, RetrievalResult] = {}
        fusion_scores: dict[str, float] = defaultdict(float)

        for source_name, candidates_in_source in candidates_by_source.items():
            weight = self.source_weights.get(source_name, 1.0)
            if weight == 0:
                continue

            for rank, candidate in enumerate(candidates_in_source, start=1):
                chunk_id = candidate.chunk_id
                if chunk_id not in candidates:
                    candidates[chunk_id] = candidate
                fusion_scores[chunk_id] += weight / (self.k + rank)

        reranked_ids = sorted(
            fusion_scores,
            key=lambda chunk_id: (-fusion_scores[chunk_id], chunk_id),
        )

        reranked: list[RetrievalResult] = []
        for chunk_id in reranked_ids[: request.limit]:
            candidate = candidates[chunk_id]
            reranked.append(
                RetrievalResult(
                    chunk_id=candidate.chunk_id,
                    document_id=candidate.document_id,
                    page_no=candidate.page_no,
                    block_ids=candidate.block_ids,
                    section=candidate.section,
                    text=candidate.text,
                    score=fusion_scores[chunk_id],
                    distance=candidate.distance,
                    embedding_model=candidate.embedding_model,
                    metadata=candidate.metadata,
                )
            )
        return reranked
