from __future__ import annotations

from pathlib import Path
from typing import Any

from powerpaleontology_extraction import (
    EvidencePack,
    MentionLocation,
    TaxonRecognition,
    TaxonScopeCollection,
)

from .state import write_json_atomic


def write_report(
    *,
    source_path: Path,
    document_id: str,
    title: str | None,
    recognition: TaxonRecognition,
    location: MentionLocation,
    scopes: TaxonScopeCollection,
    evidence_packs: list[EvidencePack],
    extraction_results: list[dict[str, Any]],
    extraction_failures: list[dict[str, Any]],
    report_path: Path,
) -> dict[str, Any]:
    """汇总 pipeline 阶段产物并写出最终报告。"""

    has_failures = bool(extraction_failures)
    report: dict[str, Any] = {
        "version": 1,
        "status": "completed_with_failures" if has_failures else "success",
        "source_path": str(source_path),
        "document_id": document_id,
        "title": title,
        "counts": {
            "mentions": len(location.mentions),
            "scientific_names": len(scopes.scopes),
            "evidence_packs": len(evidence_packs),
            "successful_extractions": len(extraction_results),
            "failed_extractions": len(extraction_failures),
        },
        "warnings": {
            "recognition": [
                warning.model_dump(mode="json")
                for warning in recognition.warnings
            ],
            "mention_location": [
                warning.model_dump(mode="json")
                for warning in location.warnings
            ],
            "scopes": [
                warning.model_dump(mode="json")
                for warning in scopes.warnings
            ],
        },
        "extractions": extraction_results,
        "failed_extractions": extraction_failures,
    }

    write_json_atomic(report_path, report)
    return report
