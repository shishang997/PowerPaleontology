from __future__ import annotations

import pytest
from powerpaleontology_retrieval import RetrievalResult

from powerpaleontology_extraction import (
    ExtractionRequest,
    build_evidence_contexts,
    build_retrieval_request,
)


def _retrieval_result() -> RetrievalResult:
    return RetrievalResult(
        chunk_id="chunk-1",
        document_id="doc-1",
        page_no=2,
        block_ids=("block-1", "block-2"),
        section="Diagnosis",
        text="The shell is ovate and weakly ribbed.",
        score=0.87,
        distance=0.13,
        embedding_model="fake-all-minilm",
        metadata={"section": "Diagnosis"},
    )


class FixedRetriever:
    def retrieve(self, request):
        self.request = request
        return [_retrieval_result()]


def test_extraction_request_converts_to_filtered_retrieval_request():
    extraction_request = ExtractionRequest(
        target_taxon="Claraia aurita",
        document_id="doc-1",
        top_k=7,
        filters={"section": "Diagnosis"},
        fields=["scientific_name", "diagnosis"],
    )

    retrieval_request = build_retrieval_request(extraction_request)

    assert retrieval_request.query == (
        "Claraia aurita; scientific name taxonomic identification; diagnosis"
    )
    assert retrieval_request.limit == 7
    assert retrieval_request.where == {
        "section": "Diagnosis",
        "document_id": "doc-1",
    }


def test_retrieval_results_convert_to_evidence_context():
    request = ExtractionRequest(
        target_taxon="Claraia aurita",
        document_id="doc-1",
        top_k=3,
        fields=["diagnosis"],
    )
    retriever = FixedRetriever()

    contexts = build_evidence_contexts(request, retriever=retriever)

    assert len(contexts) == 1
    assert contexts[0].chunk_id == "chunk-1"
    assert contexts[0].document_id == "doc-1"
    assert contexts[0].block_ids == ("block-1", "block-2")
    assert contexts[0].requested_fields == ("diagnosis",)
    assert retriever.request.where["document_id"] == "doc-1"


def test_filters_cannot_override_document_id():
    request = ExtractionRequest(
        target_taxon="Claraia aurita",
        document_id="doc-1",
        filters={"document_id": "doc-2"},
    )

    with pytest.raises(ValueError, match="must match document_id"):
        build_retrieval_request(request)
