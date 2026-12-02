from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .evidence_retrieval import ChunkEvidenceUnit, EvidencePack
from .rerank import ConfidenceLevel
from .schema import EvidenceCitation


FieldFillStatus = Literal["filled", "empty"]


class GeoGPTFieldValueRef(BaseModel):
    """GeoGPT 字段填充返回的 chunk 引用。"""

    model_config = ConfigDict(frozen=True)

    chunk_id: str


class GeoGPTFieldFillResult(BaseModel):
    """GeoGPT 单字段填充的原始响应。"""

    model_config = ConfigDict(frozen=True)

    field_path: str
    status: FieldFillStatus
    value_refs: tuple[GeoGPTFieldValueRef, ...] = ()
    evidence_unit_ids: tuple[str, ...] = ()
    confidence: ConfidenceLevel


class FieldFillResult(BaseModel):
    """程序端回查 ID 后得到的字段结果。"""

    model_config = ConfigDict(frozen=True)

    field_path: str
    status: FieldFillStatus
    value: Any | None = None
    citations: tuple[EvidenceCitation, ...] = ()
    confidence: ConfidenceLevel


def normalise_geo_field_fill_result(
    raw_result: Any,
    *,
    field_path: str,
    evidence_pack: EvidencePack,
) -> tuple[GeoGPTFieldFillResult | None, list[str]]:
    """校验 GeoGPT 单字段响应的路径和 ID 归属。"""

    errors: list[str] = []
    if not isinstance(raw_result, dict):
        return None, ["GeoGPT field response is not an object"]
    if raw_result.get("field_path") != field_path:
        return None, [f"GeoGPT returned mismatched field_path: {field_path}"]
    if raw_result.get("status") not in ("filled", "empty"):
        errors.append("GeoGPT field response has invalid status")

    raw_value_refs = raw_result.get("value_refs", [])
    if not isinstance(raw_value_refs, list):
        errors.append("GeoGPT value_refs must be a list")
        raw_value_refs = []

    raw_unit_ids = raw_result.get("evidence_unit_ids", [])
    if not isinstance(raw_unit_ids, list):
        errors.append("GeoGPT evidence_unit_ids must be a list")
        raw_unit_ids = []

    confidence = raw_result.get("confidence")
    if confidence not in ("high", "medium", "low"):
        errors.append("GeoGPT field response has invalid confidence")

    if errors:
        return None, errors

    allowed_unit_ids = {
        unit.unit_id: unit
        for unit in evidence_units(evidence_pack)
    }
    allowed_chunk_ids = {
        unit.chunk_id
        for unit in evidence_units(evidence_pack)
    }

    value_refs: list[GeoGPTFieldValueRef] = []
    invalid_value_refs = 0
    for item in raw_value_refs:
        chunk_id = item.get("chunk_id") if isinstance(item, dict) else None
        if chunk_id not in allowed_chunk_ids:
            invalid_value_refs += 1
            continue
        value_refs.append(GeoGPTFieldValueRef(chunk_id=chunk_id))

    evidence_unit_ids: list[str] = []
    for item in raw_unit_ids:
        if item not in allowed_unit_ids:
            errors.append(f"GeoGPT evidence_unit_ids contains unknown unit_id: {item}")
            continue
        evidence_unit_ids.append(item)

    if invalid_value_refs and evidence_unit_ids:
        invalid_value_refs = 0
    elif invalid_value_refs:
        errors.append(
            f"GeoGPT value_refs contains {invalid_value_refs} invalid references"
        )

    if errors:
        return None, errors

    return (
        GeoGPTFieldFillResult(
            field_path=field_path,
            status=raw_result["status"],
            value_refs=tuple(value_refs),
            evidence_unit_ids=tuple(evidence_unit_ids),
            confidence=confidence,
        ),
        errors,
    )


def evidence_units(evidence_pack: EvidencePack) -> tuple[ChunkEvidenceUnit, ...]:
    """返回 evidence pack 中全部可引用单元。"""

    return tuple(
        (
            *evidence_pack.direct_evidence,
            *evidence_pack.scope_context,
            *evidence_pack.comparison_evidence,
        )
    )
