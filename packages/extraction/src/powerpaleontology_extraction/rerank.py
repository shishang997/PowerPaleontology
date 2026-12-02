from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .evidence_retrieval import EvidencePack
from .taxon_recognition import RecognitionWarning
from .taxon_scope import TaxonScope


ConfidenceLevel = Literal["high", "medium", "low"]


class GeoGPTRerankedChunk(BaseModel):
    """GeoGPT 重排返回的单个 chunk 引用。"""

    model_config = ConfigDict(frozen=True)

    rank: int = Field(ge=1)
    chunk_id: str
    confidence: ConfidenceLevel


class GeoGPTRerankResult(BaseModel):
    """一个 scope 内经过 GeoGPT 重排的 chunk 结果。"""

    model_config = ConfigDict(frozen=True)

    scope_id: str
    reranked_chunks: tuple[GeoGPTRerankedChunk, ...]
    rerank_fallback: bool = False


def _normalise_scope_id(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _normalise_chunk_id(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _normalise_confidence(value: object) -> ConfidenceLevel | None:
    return value if value in ("high", "medium", "low") else None


def normalise_geo_rerank_result(
    raw_result: Any,
    *,
    scope: TaxonScope,
    top_k: int,
) -> tuple[GeoGPTRerankResult, list[RecognitionWarning]]:
    """过滤并截断 GeoGPT 返回的 chunk ID 引用。"""

    warnings: list[RecognitionWarning] = []
    if not isinstance(raw_result, dict):
        return fallback_geo_rerank_result(scope), warnings

    raw_scope_id = _normalise_scope_id(raw_result.get("scope_id"))
    if raw_scope_id != scope.scope_id:
        return fallback_geo_rerank_result(scope), warnings

    raw_chunks = raw_result.get("reranked_chunks")
    if not isinstance(raw_chunks, list):
        return fallback_geo_rerank_result(scope), warnings

    allowed_chunk_ids = set(scope.chunk_ids)
    seen_chunk_ids: set[str] = set()
    candidates: list[tuple[int, GeoGPTRerankedChunk]] = []
    for index, item in enumerate(raw_chunks):
        if not isinstance(item, dict):
            continue

        chunk_id = _normalise_chunk_id(item.get("chunk_id"))
        confidence = _normalise_confidence(item.get("confidence"))
        if chunk_id is None or confidence is None:
            continue
        if chunk_id not in allowed_chunk_ids:
            warnings.append(
                RecognitionWarning(
                    code="rerank_unknown_chunk_id",
                    message=f"GeoGPT rerank returned unknown chunk_id: {chunk_id}",
                )
            )
            continue
        if chunk_id in seen_chunk_ids:
            continue

        rank = item.get("rank")
        normalised_rank = (
            rank
            if isinstance(rank, int) and not isinstance(rank, bool) and rank >= 1
            else index + 1
        )
        seen_chunk_ids.add(chunk_id)
        candidates.append(
            (
                normalised_rank,
                GeoGPTRerankedChunk(
                    rank=normalised_rank,
                    chunk_id=chunk_id,
                    confidence=confidence,
                ),
            )
        )

    candidates.sort(key=lambda candidate: (candidate[0], candidate[1].chunk_id))
    truncated = candidates[:top_k]
    for rank, chunk in enumerate(truncated, start=1):
        truncated[rank - 1] = (
            rank,
            chunk[1].model_copy(update={"rank": rank}),
        )

    if not truncated:
        warnings.append(
            RecognitionWarning(
                code="rerank_no_valid_chunks",
                message="GeoGPT rerank returned no valid chunks; falling back",
            )
        )
        return fallback_geo_rerank_result(scope), warnings

    return (
        GeoGPTRerankResult(
            scope_id=scope.scope_id,
            reranked_chunks=tuple(chunk for _, chunk in truncated),
        ),
        warnings,
    )


def fallback_geo_rerank_result(scope: TaxonScope) -> GeoGPTRerankResult:
    """GeoGPT 重排失败时回退到检索阶段阅读顺序。"""

    return GeoGPTRerankResult(
        scope_id=scope.scope_id,
        reranked_chunks=tuple(
            GeoGPTRerankedChunk(
                rank=rank,
                chunk_id=chunk_id,
                confidence="low",
            )
            for rank, chunk_id in enumerate(scope.chunk_ids, start=1)
        ),
        rerank_fallback=True,
    )


def allowed_rerank_chunk_ids(
    *,
    scope: TaxonScope,
    evidence_pack: EvidencePack,
) -> tuple[str, ...]:
    """返回当前 scope 内允许 GeoGPT 引用的 chunk ID。"""

    evidence_chunk_ids = {
        unit.chunk_id
        for unit in (
            *evidence_pack.direct_evidence,
            *evidence_pack.scope_context,
            *evidence_pack.comparison_evidence,
        )
    }
    return tuple(
        chunk_id
        for chunk_id in scope.chunk_ids
        if chunk_id in evidence_chunk_ids
    )
