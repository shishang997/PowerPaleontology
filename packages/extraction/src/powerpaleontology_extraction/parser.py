from __future__ import annotations

import json
import re
from collections.abc import Collection
from copy import deepcopy
from typing import Any

from pydantic import ValidationError

from .evidence_retrieval import ChunkEvidenceUnit
from .evidence_retrieval import ChunkEvidenceRole
from .schema import TaxonExtraction
from .schema import DESCRIPTION_FIELDS, TAXONOMIC_RANKS
from .validation import EvidenceValidationError, validate_taxon_extraction


class TaxonExtractionParseError(ValueError):
    """模型输出不是合法的 TaxonExtraction JSON。"""


_CODE_FENCE_PATTERN = re.compile(
    r"^```(?:json)?\s*(?P<json>.*)\s*```$",
    flags=re.IGNORECASE | re.DOTALL,
)

_ROLE_PRIORITY: dict[ChunkEvidenceRole, int] = {
    "direct": 0,
    "scope_context": 1,
    "comparison": 2,
}


def _normalized(value: str) -> str:
    return " ".join(value.split()).casefold()


def _supported_quote(unit: ChunkEvidenceUnit, quote: str) -> bool:
    evidence_text = "\n".join(
        text
        for text in (unit.text, unit.section or "")
        if text
    )
    return _normalized(quote) in _normalized(evidence_text)


def _repair_citation_metadata(
    payload: dict[str, Any],
    *,
    evidence_units: Collection[ChunkEvidenceUnit],
) -> dict[str, Any]:
    """用可唯一定位的 evidence unit 校正模型写错的引用元数据。"""

    units_by_id = {unit.unit_id: unit for unit in evidence_units}
    citations = payload.get("evidence")
    if not isinstance(citations, dict):
        return payload

    for field_citations in citations.values():
        if not isinstance(field_citations, list):
            continue

        for citation in field_citations:
            if not isinstance(citation, dict):
                continue

            unit = units_by_id.get(citation.get("unit_id"))
            if unit is None:
                continue

            quote = citation.get("quote")
            if not isinstance(quote, str):
                continue
            if not _supported_quote(unit, quote):
                continue

            citation["chunk_id"] = unit.chunk_id
            citation["unit_id"] = unit.unit_id

    return payload


def _repair_invalid_evidence(
    payload: dict[str, Any],
    *,
    evidence_units: Collection[ChunkEvidenceUnit],
) -> dict[str, Any]:
    """Remove citations whose quotes do not occur in the supplied evidence."""

    units_by_id = {unit.unit_id: unit for unit in evidence_units}
    citations = payload.get("evidence")
    if not isinstance(citations, dict):
        return payload

    for field_path in list(citations):
        raw_citations = citations.get(field_path)
        if not isinstance(raw_citations, list):
            continue

        if not raw_citations:
            citations.pop(field_path, None)
            value = _repairable_value(field_path, payload.get("record", {}))
            if value is not None and value != []:
                _clear_repairable_value(field_path, payload["record"])
            continue

        retained = []
        for citation in raw_citations:
            if not isinstance(citation, dict):
                continue
            unit = units_by_id.get(str(citation.get("unit_id") or ""))
            if unit is None:
                continue
            quote = citation.get("quote")
            if not isinstance(quote, str) or not _supported_quote(unit, quote):
                continue
            retained.append(citation)

        if len(retained) != len(raw_citations):
            if retained:
                citations[field_path] = retained
            else:
                citations.pop(field_path, None)
                value = _repairable_value(field_path, payload.get("record", {}))
                if value is not None and value != []:
                    _clear_repairable_value(field_path, payload["record"])

    return payload


def _repairable_value(field_path: str, record: dict[str, Any]) -> Any:
    container = record
    path_parts = field_path.split(".")[1:]
    for part in path_parts[:-1]:
        container = container.get(part)
        if not isinstance(container, dict):
            return None
    return container.get(path_parts[-1])


def _clear_repairable_value(field_path: str, record: dict[str, Any]) -> None:
    container = record
    path_parts = field_path.split(".")[1:]
    for part in path_parts[:-1]:
        container = container[part]
    container[path_parts[-1]] = None


def _target_units(
    evidence_units: Collection[ChunkEvidenceUnit],
    target_taxon: str,
) -> list[ChunkEvidenceUnit]:
    target_fold = _normalized(target_taxon)
    candidates = [
        unit
        for unit in evidence_units
        if getattr(unit, "target_mention_ids", ())
        or target_fold in _normalized(unit.text)
    ]
    return sorted(candidates, key=lambda unit: _ROLE_PRIORITY.get(unit.role, 99))


_TAXON_LEVEL_LABELS: tuple[tuple[str, str], ...] = (
    (r"\bsubgenus\b", "subgenus"),
    (r"\bsubgen\.", "subgenus"),
    (r"\bspecies\b", "species"),
    (r"\bsp\.", "species"),
    (r"\bsubspecies\b", "subspecies"),
    (r"\bsubsp\.", "subspecies"),
    (r"\bvariety\b", "variety"),
    (r"\bvar\.", "variety"),
    (r"\bform\b", "form"),
    (r"\bf\.", "form"),
    (r"\bgenus\b", "genus"),
    (r"\bgen\.", "genus"),
)


def _detect_taxon_level(
    scientific_name: str,
    evidence_units: Collection[ChunkEvidenceUnit],
) -> str | None:
    """Detect the rank from a taxonomic heading in the supplied evidence."""

    escaped_name = re.escape(_normalized(scientific_name))
    candidates = [
        unit
        for unit in evidence_units
        if escaped_name in _normalized(unit.section or "")
        or escaped_name in _normalized(unit.text)
    ]
    subgenus_pattern = re.compile(
        rf"\b\w+\b\s+\(\s*{escaped_name}\s*\)",
        flags=re.IGNORECASE,
    )
    if any(
        subgenus_pattern.search(unit.text) or subgenus_pattern.search(unit.section or "")
        for unit in candidates
    ):
        return "subgenus"
    for rank_pattern, taxon_level in _TAXON_LEVEL_LABELS:
        pattern = re.compile(
            rf"{rank_pattern}\s+.*?\b{escaped_name}\b",
            flags=re.IGNORECASE,
        )
        if any(
            pattern.search(unit.section or "") or pattern.search(unit.text)
            for unit in candidates
        ):
            return taxon_level
    return None


def _repair_missing_evidence(
    payload: dict[str, Any],
    *,
    evidence_units: Collection[ChunkEvidenceUnit],
    target_taxon: str,
) -> dict[str, Any]:
    """为缺失 evidence 的非空字段补引用；无法验证的值归为 null。"""

    if not evidence_units or "record" not in payload:
        return payload

    payload = deepcopy(payload)
    record = payload["record"]
    field_paths = {
        "record.scientific_name",
        "record.taxon_level",
        "record.synonymy",
        *(f"record.taxonomic_classification.{rank}" for rank in TAXONOMIC_RANKS),
        *(f"record.descriptions.{field_name}" for field_name in DESCRIPTION_FIELDS),
    }
    citations = payload.setdefault("evidence", {})
    candidate_units = _target_units(evidence_units, target_taxon)

    for field_path in field_paths:
        if citations.get(field_path):
            continue

        value = _repairable_value(field_path, record)

        if (
            field_path == "record.taxon_level"
            and value is None
            and record.get("scientific_name")
        ):
            detected_level = _detect_taxon_level(
                str(record["scientific_name"]),
                evidence_units,
            )
            if detected_level:
                record["taxon_level"] = detected_level
                value = detected_level

        if value is None or value == []:
            continue

        if field_path == "record.taxon_level" and candidate_units:
            unit = candidate_units[0]
            citations[field_path] = [{
                "chunk_id": unit.chunk_id,
                "unit_id": unit.unit_id,
                "quote": unit.text,
            }]
            continue

        values = value if isinstance(value, list) else [value]
        repaired_citations = []
        supported_values = []
        for item in values:
            if not isinstance(item, str) or not item.strip():
                continue
            normalized_item = _normalized(item)
            unit = next(
                (
                    candidate
                    for candidate in candidate_units
                    if normalized_item in _normalized(candidate.text)
                ),
                None,
            )
            if unit is None:
                continue
            supported_values.append(item)
            citation = {
                "chunk_id": unit.chunk_id,
                "unit_id": unit.unit_id,
                "quote": unit.text,
            }
            if citation not in repaired_citations:
                repaired_citations.append(citation)

        if not repaired_citations:
            _clear_repairable_value(field_path, record)
            continue

        if isinstance(value, list):
            if isinstance(record.get("synonymy"), list) and field_path == "record.synonymy":
                record["synonymy"] = supported_values
            elif field_path.startswith("record.descriptions."):
                field_name = field_path.rsplit(".", 1)[-1]
                if record.get("descriptions", {}).get(field_name) is not None:
                    record["descriptions"][field_name] = supported_values
            citations[field_path] = repaired_citations
        else:
            citations[field_path] = repaired_citations
    if record.get("scientific_name") is not None and record.get("taxon_level") is not None and not citations.get("record.scientific_name"):
        record["scientific_name"] = None
        record["taxon_level"] = None
        citations.pop("record.taxon_level", None)

    return payload


def _extract_json_text(raw_response: str) -> str:
    """从模型输出中提取一个顶层 JSON 对象文本。"""

    text = raw_response.strip()
    if not text:
        raise TaxonExtractionParseError("model response is empty")

    code_fence_match = _CODE_FENCE_PATTERN.fullmatch(text)
    if code_fence_match:
        text = code_fence_match.group("json").strip()

    first_brace = text.find("{")
    last_brace = text.rfind("}")
    if first_brace == -1 or last_brace <= first_brace:
        raise TaxonExtractionParseError(
            "model response must contain exactly one JSON object"
        )
    return text[first_brace : last_brace + 1]


def parse_taxon_extraction(
    raw_response: str,
    *,
    allowed_chunk_ids: Collection[str] | None = None,
    evidence_units: Collection[ChunkEvidenceUnit] | None = None,
    target_taxon: str | None = None,
) -> TaxonExtraction:
    """解析模型输出，并校验为完整 TaxonExtraction。"""

    json_text = _extract_json_text(raw_response)
    try:
        payload = json.loads(json_text, strict=False)
    except json.JSONDecodeError as error:
        raise TaxonExtractionParseError(
            f"model response is not valid JSON: {error.msg}"
        ) from error

    if not isinstance(payload, dict):
        raise TaxonExtractionParseError("model response must be a JSON object")

    if evidence_units is not None:
        payload = _repair_citation_metadata(
            payload,
            evidence_units=evidence_units,
        )
        payload = _repair_invalid_evidence(
            payload,
            evidence_units=evidence_units,
        )
        payload = _repair_missing_evidence(
            payload,
            evidence_units=evidence_units,
            target_taxon=target_taxon or "",
        )

    try:
        extraction = TaxonExtraction.model_validate(payload)
    except ValidationError as error:
        raise TaxonExtractionParseError(
            "model response failed TaxonExtraction validation"
        ) from error

    try:
        resolved_chunk_ids = (
            allowed_chunk_ids
            if allowed_chunk_ids is not None
            else {unit.chunk_id for unit in (evidence_units or ())}
        )
        extraction.validate_allowed_chunk_ids(resolved_chunk_ids)
    except ValueError as error:
        raise TaxonExtractionParseError(str(error)) from error

    if evidence_units is not None:
        try:
            validate_taxon_extraction(
                extraction,
                evidence_units=evidence_units,
                target_taxon=target_taxon or extraction.record.scientific_name or "",
            )
        except EvidenceValidationError as error:
            raise TaxonExtractionParseError(str(error)) from error

    return extraction
