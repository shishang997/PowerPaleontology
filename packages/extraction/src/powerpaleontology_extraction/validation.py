from __future__ import annotations

import re
from collections.abc import Sequence

from .evidence_retrieval import ChunkEvidenceUnit
from .schema import TaxonExtraction


class EvidenceValidationError(ValueError):
    """抽取结果的证据引用无法通过原文或归属校验。"""


_WHITESPACE_PATTERN = re.compile(r"\s+")


def _normalized(value: str) -> str:
    return _WHITESPACE_PATTERN.sub(" ", value).strip().casefold()


_COMPARISON_FIELD_PATH = "record.descriptions.comparisons"


def validate_taxon_extraction(
    extraction: TaxonExtraction,
    *,
    evidence_units: Sequence[ChunkEvidenceUnit],
    target_taxon: str,
) -> TaxonExtraction:
    """校验 unit、chunk 与原文引用。"""

    units_by_id = {unit.unit_id: unit for unit in evidence_units}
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

            evidence_text = "\n".join(
                text
                for text in (unit.text, unit.section or "")
                if text
            )
            if _normalized(citation.quote) not in _normalized(evidence_text):
                raise EvidenceValidationError(
                    f"evidence quote is not present in evidence unit "
                    f"{unit.unit_id} for {field_path}"
                )

            if field_path == _COMPARISON_FIELD_PATH:
                continue

            has_explicit_target = (
                bool(getattr(unit, "target_mention_ids", ()))
                or target_fold in _normalized(unit.text)
                or target_fold in _normalized(unit.section or "")
            )
            if unit.role == "comparison" and not has_explicit_target:
                raise EvidenceValidationError(
                    f"non-comparison field {field_path} cannot cite "
                    f"{unit.role} unit {unit.unit_id} without explicit "
                    f"target attribution"
                )

    return extraction
