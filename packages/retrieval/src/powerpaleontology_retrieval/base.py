from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
from typing import Any

from powerpaleontology_core import BBox, ChunkPageSpan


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
    bbox: BBox | None = None
    page_spans: list[ChunkPageSpan] = field(default_factory=list)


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
    bbox: BBox | None = None
    page_spans: list[ChunkPageSpan] = field(default_factory=list)


