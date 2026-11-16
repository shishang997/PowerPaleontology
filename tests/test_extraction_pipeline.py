from __future__ import annotations

import json

from powerpaleontology_retrieval import RetrievalResult

from powerpaleontology_extraction import (
    EvidenceUnit,
    ExtractionRequest,
    PromptCompleter,
    run_taxon_extraction,
    run_taxon_extraction_from_units,
)
from powerpaleontology_geogpt_adapter import FakeGeoGPTAdapter


def _retrieval_result() -> RetrievalResult:
    return RetrievalResult(
        chunk_id="chunk-1",
        document_id="doc-1",
        page_no=1,
        block_ids=("block-1",),
        section="Diagnosis",
        text="Claraia aurita has an ovate shell.",
        score=0.9,
        distance=0.1,
        embedding_model="fake-all-minilm",
        metadata={"section": "Diagnosis"},
    )


class FixedRetriever:
    def retrieve(self, request):
        self.request = request
        return [_retrieval_result()]


def _response() -> str:
    return json.dumps(
        {
            "record": {
                "scientific_name": "Claraia aurita",
                "taxon_level": "species",
            },
            "evidence": {
                "record.scientific_name": [
                    {
                        "chunk_id": "chunk-1",
                        "unit_id": "unit-chunk-1",
                        "sentence_id": "unit-chunk-1",
                        "quote": "Claraia aurita has an ovate shell.",
                    }
                ],
                "record.taxon_level": [
                    {
                        "chunk_id": "chunk-1",
                        "unit_id": "unit-chunk-1",
                        "sentence_id": "unit-chunk-1",
                        "quote": "Claraia aurita has an ovate shell.",
                    }
                ],
            },
        },
        ensure_ascii=False,
    )


def test_pipeline_connects_retrieval_prompt_and_parser():
    request = ExtractionRequest(
        target_taxon="Claraia aurita",
        document_id="doc-1",
        top_k=2,
        fields=["scientific_name", "taxon_level"],
    )
    retriever = FixedRetriever()
    adapter = FakeGeoGPTAdapter(response=_response())

    extraction = run_taxon_extraction(
        request,
        retriever=retriever,
        adapter=adapter,
    )

    assert isinstance(adapter, PromptCompleter)
    retrieval_request = retriever.request
    assert retrieval_request
    assert retrieval_request.where["document_id"] == "doc-1"
    assert "TARGET_TAXON:\nClaraia aurita" in adapter.calls[0]
    assert "unit_id: unit-chunk-1" in adapter.calls[0]
    assert extraction.record.scientific_name == "Claraia aurita"
    assert extraction.record.taxon_level == "species"


def test_pipeline_from_units_derives_allowed_chunks():
    response = _response()
    adapter = FakeGeoGPTAdapter(response=response)

    extraction = run_taxon_extraction_from_units(
        "Claraia aurita",
        "doc-1",
        evidence_units=[
            EvidenceUnit(
                unit_id="unit-chunk-1",
                document_id="doc-1",
                chunk_id="chunk-1",
                block_ids=("block-1",),
                paragraph_id="chunk-1-paragraph-0001",
                page_no=1,
                section="Diagnosis",
                sentence_id="unit-chunk-1",
                text="Claraia aurita has an ovate shell.",
                char_start=0,
                char_end=34,
                role="direct",
            )
        ],
        adapter=adapter,
    )

    assert extraction.record.scientific_name == "Claraia aurita"
