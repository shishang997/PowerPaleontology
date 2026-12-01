from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence
from typing import Any

from .base import LexicalDocument, RetrievalRequest, RetrievalResult


_TOKEN_PATTERN = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]")


def tokenize_for_bm25(text: str) -> tuple[str, ...]:
    """为 BM25 做轻量分词：英文按词，中文按单字。"""

    return tuple(_TOKEN_PATTERN.findall(text.casefold()))


class BM25LexicalRetriever:
    """无外部依赖的 BM25 lexical retriever。"""

    def __init__(
        self,
        *,
        documents: Sequence[LexicalDocument],
        k1: float = 1.5,
        b: float = 0.75,
    ) -> None:
        if k1 <= 0:
            raise ValueError("k1 must be greater than 0")
        if b < 0 or b > 1:
            raise ValueError("b must be between 0 and 1")
        self.documents = list(documents)
        self.k1 = k1
        self.b = b
        self._doc_tokens = [tokenize_for_bm25(doc.text) for doc in self.documents]
        self._doc_term_counts = [Counter(tokens) for tokens in self._doc_tokens]
        self._doc_lengths = [len(tokens) for tokens in self._doc_tokens]
        self._average_doc_length = (
            sum(self._doc_lengths) / len(self._doc_lengths)
            if self._doc_lengths
            else 0.0
        )

    def retrieve(self, request: RetrievalRequest) -> list[RetrievalResult]:
        if not request.query.strip():
            raise ValueError("query must not be empty")
        if request.limit <= 0:
            raise ValueError("limit must be greater than 0")

        query_tokens = tokenize_for_bm25(request.query)
        if not query_tokens:
            return []

        scored: list[tuple[float, int]] = []
        for index, (document, term_counts) in enumerate(
            zip(self.documents, self._doc_term_counts, strict=True)
        ):
            if not self._matches_where(document.metadata, request.where):
                continue

            score = self._score_document(
                query_tokens=query_tokens,
                term_counts=term_counts,
                doc_length=self._doc_lengths[index],
            )
            if score > 0:
                scored.append((score, index))

        scored.sort(key=lambda item: (-item[0], self.documents[item[1]].chunk_id))

        max_score = scored[0][0] if scored else 0.0
        results: list[RetrievalResult] = []
        for score, index in scored[: request.limit]:
            document = self.documents[index]
            normalized_score = score / max_score if max_score > 0 else 0.0
            results.append(
                RetrievalResult(
                    chunk_id=document.chunk_id,
                    document_id=document.document_id,
                    page_no=document.page_no,
                    block_ids=document.block_ids,
                    section=document.section,
                    text=document.text,
                    score=normalized_score,
                    distance=0.0,
                    embedding_model=document.embedding_model,
                    metadata=document.metadata,
                    bbox=document.bbox,
                    page_spans=list(document.page_spans),
                )
            )
        return results

    def _score_document(
        self,
        *,
        query_tokens: Sequence[str],
        term_counts: Counter[str],
        doc_length: int,
    ) -> float:
        if doc_length == 0 or self._average_doc_length == 0:
            return 0.0

        score = 0.0
        for token in query_tokens:
            frequency = term_counts.get(token, 0)
            if frequency == 0:
                continue

            document_frequency = sum(
                1 for counts in self._doc_term_counts if counts.get(token, 0) > 0
            )
            inverse_document_frequency = math.log(
                1
                + (len(self.documents) - document_frequency + 0.5)
                / (document_frequency + 0.5)
            )
            term_frequency_component = frequency * (self.k1 + 1) / (
                frequency
                + self.k1
                * (1 - self.b + self.b * doc_length / self._average_doc_length)
            )
            score += inverse_document_frequency * term_frequency_component
        return score

    @staticmethod
    def _matches_where(
        metadata: dict[str, Any],
        where: dict[str, Any] | None,
    ) -> bool:
        if not where:
            return True

        for key, value in where.items():
            if key == "$and":
                if not all(
                    BM25LexicalRetriever._matches_where(metadata, condition)
                    for condition in value
                ):
                    return False
            elif key == "$or":
                if not any(
                    BM25LexicalRetriever._matches_where(metadata, condition)
                    for condition in value
                ):
                    return False
            elif metadata.get(key) != value:
                return False
        return True
