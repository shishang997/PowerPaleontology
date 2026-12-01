from __future__ import annotations

import json
from typing import Any, Protocol

from powerpaleontology_extraction import (
    EvidencePack,
    ExtractionRequest,
    TaxonExtraction,
    build_strict_taxon_extraction_prompt,
    parse_taxon_extraction,
)


class GeminiCompleter(Protocol):
    def complete(self, prompt: str) -> dict[str, Any]: ...


def extract_taxa(
    *,
    evidence_packs: list[EvidencePack],
    gemini_adapter: GeminiCompleter,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """用 Gemini 逐个目标抽取；单个目标失败不中断流程。"""

    results: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []

    for evidence_pack in evidence_packs:
        try:
            extraction = _extract_one(evidence_pack, gemini_adapter)
        except Exception as error:
            failures.append(
                {
                    "scope_id": evidence_pack.scope_id,
                    "target_verbatim_name": evidence_pack.target_verbatim_name,
                    "target_scientific_name": evidence_pack.target_scientific_name,
                    "failure_class": "gemini_extraction_error",
                    "exception_type": type(error).__name__,
                    "failure_reason": str(error),
                }
            )
            continue

        results.append(
            {
                "scope_id": evidence_pack.scope_id,
                "target_verbatim_name": evidence_pack.target_verbatim_name,
                "target_scientific_name": evidence_pack.target_scientific_name,
                "extraction": extraction.model_dump(mode="json"),
            }
        )

    return results, failures


def _extract_one(
    evidence_pack: EvidencePack,
    gemini_adapter: GeminiCompleter,
) -> TaxonExtraction:
    prompt = build_strict_taxon_extraction_prompt_from_pack(evidence_pack)
    response_payload = gemini_adapter.complete(prompt)
    raw_response = json.dumps(
        response_payload,
        ensure_ascii=False,
    )
    evidence_units = (
        *evidence_pack.direct_evidence,
        *evidence_pack.scope_context,
        *evidence_pack.comparison_evidence,
    )
    return parse_taxon_extraction(
        raw_response,
        evidence_units=evidence_units,
        target_taxon=evidence_pack.target_verbatim_name,
    )


def build_strict_taxon_extraction_prompt_from_pack(
    evidence_pack: EvidencePack,
) -> str:
    request = ExtractionRequest(
        target_taxon=evidence_pack.target_verbatim_name,
        document_id=evidence_pack.document_id,
    )
    return build_strict_taxon_extraction_prompt(
        request,
        evidence_pack=evidence_pack,
    )
