from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from powerpaleontology_embedding_adapter import EmbeddingAdapter

from powerpaleontology_retrieval import (
    BM25LexicalRetriever,
    LexicalDocument,
    RetrievalRequest,
)

from .evidence_selector import SentenceIndexEntry


def _cosine_similarity(
    left: Sequence[float],
    right: Sequence[float],
) -> float:
    if not left or not right:
        return 0.0
    dot_product = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    if left_norm == 0 or right_norm == 0:
        return 0.0
    return dot_product / (left_norm * right_norm)


@dataclass(frozen=True)
class SentenceRetrievalResult:
    """一次 sentence-level 检索返回的候选。"""

    sentence: SentenceIndexEntry
    score: float


class SentenceVectorIndex:
    """复用当前 embedding adapter 的内存 sentence 向量索引。"""

    def __init__(
        self,
        *,
        sentences: Sequence[SentenceIndexEntry],
        embedding_adapter: EmbeddingAdapter | None = None,
    ) -> None:
        self.sentences = list(sentences)
        self.embedding_adapter = embedding_adapter
        self.vectors: list[list[float]] = []
        if embedding_adapter is None or not self.sentences:
            return

        self.vectors = embedding_adapter.embed_texts(
            [sentence.text for sentence in self.sentences],
        )
        if len(self.vectors) != len(self.sentences):
            raise ValueError("embedding adapter returned mismatched sentence vectors")

    def retrieve(self, *, query: str, limit: int) -> list[SentenceRetrievalResult]:
        if not query.strip() or self.embedding_adapter is None or not self.sentences:
            return []

        query_vectors = self.embedding_adapter.embed_texts([query])
        if not query_vectors:
            return []
        query_vector = query_vectors[0]

        scored: list[tuple[float, int]] = []
        for index, vector in enumerate(self.vectors):
            if len(vector) != len(query_vector):
                raise ValueError("embedding dimension changed during retrieval")
            score = _cosine_similarity(query_vector, vector)
            if score > 0:
                scored.append((score, index))

        scored.sort(key=lambda item: (-item[0], self.sentences[item[1]].sentence_id))
        return [
            SentenceRetrievalResult(
                sentence=self.sentences[index],
                score=score,
            )
            for score, index in scored[:limit]
        ]


class SentenceHybridRetriever:
    """BM25 + sentence embedding 的混合检索器。"""

    def __init__(
        self,
        *,
        sentences: Sequence[SentenceIndexEntry],
        embedding_adapter: EmbeddingAdapter | None = None,
        candidate_limit: int = 40,
        rrf_k: int = 60,
    ) -> None:
        if candidate_limit <= 0:
            raise ValueError("candidate_limit must be greater than 0")
        if rrf_k <= 0:
            raise ValueError("rrf_k must be greater than 0")

        self.sentences = list(sentences)
        self.candidate_limit = candidate_limit
        self.rrf_k = rrf_k
        self._sentence_by_id = {sentence.sentence_id: sentence for sentence in self.sentences}
        self._lexical_retriever = BM25LexicalRetriever(
            documents=[
                LexicalDocument(
                    chunk_id=sentence.chunk_id,
                    document_id=sentence.document_id,
                    page_no=sentence.page_no,
                    block_ids=sentence.block_ids,
                    section=sentence.section,
                    text=sentence.text,
                    embedding_model="sentence-lexical",
                    metadata={
                        "sentence_id": sentence.sentence_id,
                        "paragraph_id": sentence.paragraph_id,
                    },
                )
                for sentence in self.sentences
            ],
        )
        self._semantic_index = SentenceVectorIndex(
            sentences=self.sentences,
            embedding_adapter=embedding_adapter,
        )

    def retrieve(self, *, query: str, limit: int) -> list[SentenceRetrievalResult]:
        if limit <= 0:
            raise ValueError("limit must be greater than 0")

        request = RetrievalRequest(
            query=query,
            limit=min(self.candidate_limit, max(len(self.sentences), 1)),
        )
        lexical_results = self._lexical_retriever.retrieve(request)
        semantic_results = self._semantic_index.retrieve(
            query=query,
            limit=min(self.candidate_limit, max(len(self.sentences), 1)),
        )

        fusion_scores: dict[str, float] = {}
        result_by_sentence_id: dict[str, SentenceRetrievalResult] = {}
        for source_rank, results in enumerate((lexical_results, semantic_results)):
            for rank, result in enumerate(results, start=1):
                if isinstance(result, SentenceRetrievalResult):
                    sentence_id = result.sentence.sentence_id
                    sentence = result.sentence
                    source_score = result.score
                else:
                    raw_sentence_id = result.metadata.get("sentence_id")
                    if not isinstance(raw_sentence_id, str):
                        continue
                    sentence_id = raw_sentence_id
                    sentence = self._sentence_by_id.get(sentence_id)
                    source_score = result.score
                    if sentence is None:
                        continue
                fusion_scores[sentence_id] = fusion_scores.get(sentence_id, 0.0) + 1 / (
                    self.rrf_k + rank
                )
                result_by_sentence_id.setdefault(
                    sentence_id,
                    SentenceRetrievalResult(
                        sentence=sentence,
                        score=source_score,
                    ),
                )

        ranked = sorted(
            fusion_scores,
            key=lambda sentence_id: (-fusion_scores[sentence_id], sentence_id),
        )
        return [
            SentenceRetrievalResult(
                sentence=result_by_sentence_id[sentence_id].sentence,
                score=fusion_scores[sentence_id],
            )
            for sentence_id in ranked[:limit]
        ]
