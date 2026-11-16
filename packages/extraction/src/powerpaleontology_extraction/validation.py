from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel

from .evidence_selector import EvidenceUnit
from .schema import TaxonExtraction


class EvidenceValidationError(ValueError):
    """抽取结果的证据引用无法通过原文或归属校验。"""


_WHITESPACE_PATTERN = re.compile(r"\s+")


class EvidenceValidationWarning(BaseModel):
    """不会使记录失败，但需要人工复核的低置信证据。"""

    field_path: str
    chunk_id: str
    unit_id: str
    sentence_id: str
    quote: str
    code: Literal["low_confidence_attribution"]
    reason: str


def _normalized(value: str) -> str:
    return _WHITESPACE_PATTERN.sub(" ", value).strip().casefold()


def _has_target_context(
    *,
    unit: EvidenceUnit,
    quote: str,
    target_taxon: str,
) -> bool:
    if unit.target_mention_ids:
        return True
    target_fold = _normalized(target_taxon)
    return target_fold in _normalized(quote) or target_fold in _normalized(unit.text)


def collect_evidence_validation_warnings(
    extraction: TaxonExtraction,
    *,
    evidence_units: Sequence[EvidenceUnit],
    target_taxon: str,
) -> tuple[EvidenceValidationWarning, ...]:
    """返回低置信引用；这类记录保留结果但应进入人工复核。"""

    units_by_id = {unit.unit_id: unit for unit in evidence_units}
    warnings: list[EvidenceValidationWarning] = []

    for field_path, citations in extraction.evidence.items():
        for citation in citations:
            unit = units_by_id.get(citation.unit_id or "")
            if unit is None:
                continue

            has_target_context = _has_target_context(
                unit=unit,
                quote=citation.quote,
                target_taxon=target_taxon,
            )
            normalized_quote = _normalized(citation.quote)
            has_other_taxon_in_quote = any(
                _normalized(name) in normalized_quote
                for name in unit.other_taxon_names
            )
            if not has_target_context and has_other_taxon_in_quote:
                warnings.append(
                    EvidenceValidationWarning(
                        field_path=field_path,
                        chunk_id=citation.chunk_id,
                        unit_id=unit.unit_id,
                        sentence_id=unit.sentence_id,
                        quote=citation.quote,
                        code="low_confidence_attribution",
                        reason=(
                            "The quote mentions another taxon but does not "
                            "contain the target taxon or target context."
                        ),
                    )
                )

    return tuple(warnings)


def validate_taxon_extraction(
    extraction: TaxonExtraction,
    *,
    evidence_units: Sequence[EvidenceUnit],
    target_taxon: str,
) -> TaxonExtraction:
    """校验 unit、sentence、quote 与目标类群归属。"""

    units_by_id = {unit.unit_id: unit for unit in evidence_units}
    sentences_by_id = {unit.sentence_id: unit for unit in evidence_units}
    target_fold = _normalized(target_taxon)

    for field_path, citations in extraction.evidence.items():
        for citation in citations:
            if not citation.unit_id:
                raise EvidenceValidationError(
                    f"evidence for {field_path} must include unit_id"
                )

            unit = units_by_id.get(citation.unit_id or "")
            if unit is None:
                raise EvidenceValidationError(
                    f"evidence references unknown unit_id for {field_path}: "
                    f"{citation.unit_id or '(empty)'}"
                )

            if citation.chunk_id != unit.chunk_id:
                raise EvidenceValidationError(
                    f"evidence chunk_id does not match unit_id {unit.unit_id}"
                )

            sentence_id = citation.sentence_id or ""
            if not sentence_id:
                raise EvidenceValidationError(
                    f"evidence for {field_path} must include sentence_id"
                )
            if sentence_id != unit.sentence_id or sentence_id not in sentences_by_id:
                raise EvidenceValidationError(
                    f"evidence sentence_id does not match unit_id {unit.unit_id}"
                )

            if _normalized(citation.quote) not in _normalized(unit.text):
                raise EvidenceValidationError(
                    f"evidence quote is not present in evidence unit "
                    f"{unit.unit_id} for {field_path}"
                )

            if field_path == "record.descriptions.comparisons":
                continue

            has_target_mention = bool(unit.target_mention_ids) or (
                target_fold in _normalized(unit.text)
            )
            is_other_taxon_only = bool(unit.other_taxon_names) and not has_target_mention
            if unit.role == "ambiguous" or not has_target_mention or is_other_taxon_only:
                raise EvidenceValidationError(
                    f"non-comparison field {field_path} cannot cite ambiguous "
                    f"or other-taxon evidence unit {unit.unit_id}"
                )

    return extraction
