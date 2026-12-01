from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from powerpaleontology_embedding_adapter import EmbeddingAdapter
from powerpaleontology_extraction import (
    EvidencePack,
    MentionLocation,
    ScopeEvidenceRetriever,
    TaxonRecognition,
    TaxonScopeCollection,
)


def retrieve_evidence(
    *,
    scopes: TaxonScopeCollection,
    location: MentionLocation,
    chunk_items: Sequence[Mapping[str, Any]],
    recognition: TaxonRecognition,
    embedding_adapter: EmbeddingAdapter,
) -> list[EvidencePack]:
    """为每个 scope 检索证据并注入 synonymy/history。"""

    retriever = ScopeEvidenceRetriever(embedding_adapter=embedding_adapter)
    return [
        retriever.build_evidence_pack(
            scope=scope,
            location=location,
            chunk_items=chunk_items,
            recognition=recognition,
        )
        for scope in scopes.scopes
    ]
