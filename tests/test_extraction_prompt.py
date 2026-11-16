from __future__ import annotations

import pytest
from powerpaleontology_retrieval import RetrievalResult

from powerpaleontology_extraction import (
    ExtractionRequest,
    build_strict_taxon_extraction_prompt,
    EvidenceUnit,
)


def _unit(
    document_id: str = "doc-1",
    *,
    role: str = "direct",
) -> EvidenceUnit:
    return EvidenceUnit(
        unit_id="unit-1",
        document_id=document_id,
        chunk_id="chunk-1",
        block_ids=("block-1",),
        paragraph_id="chunk-1-paragraph-0001",
        page_no=3,
        section="Diagnosis",
        sentence_id="chunk-1-sentence-0001",
        text="The shell is ovate and weakly ribbed.",
        char_start=0,
        char_end=38,
        role=role,
    )


def test_builds_strict_prompt_with_numbered_chunks():
    request = ExtractionRequest(
        target_taxon="Claraia aurita",
        document_id="doc-1",
        top_k=2,
        fields=["scientific_name", "diagnosis"],
    )

    prompt = build_strict_taxon_extraction_prompt(request, units=[_unit()])

    assert "strict paleontological structured-information extractor" in prompt
    assert "TARGET_TAXON:\nClaraia aurita" in prompt
    assert "DIRECT_EVIDENCE:\n1.\nunit_id: unit-1" in prompt
    assert "If evidence or attribution is ambiguous" in prompt
    assert "Return a single valid JSON object only" in prompt


def test_builds_grouped_prompt_by_evidence_role():
    request = ExtractionRequest(
        target_taxon="Claraia aurita",
        document_id="doc-1",
    )

    prompt = build_strict_taxon_extraction_prompt(
        request,
        units=[
            _unit(role="direct"),
            _unit(role="section_context"),
            _unit(role="comparison"),
        ],
    )

    assert "DIRECT_EVIDENCE:\n1.\nunit_id: unit-1" in prompt
    assert "SECTION_CONTEXT:\n1.\nunit_id: unit-1" in prompt
    assert "COMPARISON_EVIDENCE:\n1.\nunit_id: unit-1" in prompt


def test_builds_strict_prompt_without_chunks():
    request = ExtractionRequest(
        target_taxon="Claraia aurita",
        document_id="doc-1",
    )

    prompt = build_strict_taxon_extraction_prompt(request, units=[])

    assert "DIRECT_EVIDENCE:\n(no units)" in prompt
    assert "SECTION_CONTEXT:\n(no units)" in prompt
    assert "COMPARISON_EVIDENCE:\n(no units)" in prompt


def test_rejects_contexts_from_another_document():
    request = ExtractionRequest(
        target_taxon="Claraia aurita",
        document_id="doc-1",
    )

    with pytest.raises(ValueError, match="document_id"):
        build_strict_taxon_extraction_prompt(
            request,
            units=[_unit(document_id="doc-2")],
        )


def test_rejects_ambiguous_units_before_model_call():
    request = ExtractionRequest(
        target_taxon="Claraia aurita",
        document_id="doc-1",
    )

    with pytest.raises(ValueError, match="ambiguous"):
        build_strict_taxon_extraction_prompt(
            request,
            units=[_unit(role="ambiguous")],
        )
