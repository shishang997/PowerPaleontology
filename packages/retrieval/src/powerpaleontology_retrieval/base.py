from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Mapping, Sequence
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class RetrievalRequest:
    """一次语义检索请求。"""

    query: str
    limit: int = 10
    where: dict[str, Any] | None = None


@dataclass(frozen=True)
class RetrievalResult:
    """一次语义检索命中的证据 chunk。"""

    chunk_id: str
    document_id: str
    page_no: int
    block_ids: tuple[str, ...]
    section: str | None
    text: str
    score: float
    distance: float
    embedding_model: str
    metadata: dict[str, Any]


@dataclass(frozen=True)
class LexicalDocument:
    """一个用于 BM25 索引的 chunk 文档。"""

    chunk_id: str
    document_id: str
    page_no: int
    block_ids: tuple[str, ...]
    section: str | None
    text: str
    embedding_model: str
    metadata: dict[str, Any]


@runtime_checkable
class Retriever(Protocol):
    """检索层统一接口。"""

    def retrieve(self, request: RetrievalRequest) -> list[RetrievalResult]:
        """按检索请求返回一组证据 chunk。"""

        ...


@runtime_checkable
class Reranker(Protocol):
    """将多路召回结果重新排序的统一接口。"""

    def rerank(
        self,
        request: RetrievalRequest,
        candidates_by_source: Mapping[str, Sequence[RetrievalResult]],
    ) -> list[RetrievalResult]:
        """合并并重排多路召回结果。"""

        ...
