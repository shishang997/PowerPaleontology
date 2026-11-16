from __future__ import annotations

from powerpaleontology_extraction import (
    TaxonMentionRecord,
    build_mention_index,
    build_sentence_index,
    build_taxon_evidence_pack,
)
from powerpaleontology_extraction.sentence_retrieval import (
    SentenceHybridRetriever,
)


class _KeywordEmbeddingAdapter:
    def get_dimension(self) -> int:
        return 3

    def embed_texts(self, texts):
        vectors = []
        for text in texts:
            vectors.append(
                [
                    float("claraia" in text.casefold()),
                    float("monotis" in text.casefold()),
                    float("shell" in text.casefold()),
                ]
            )
        return vectors


def _chunk(text: str):
    return type(
        "Chunk",
        (),
        {
            "chunk_id": "chunk-1",
            "document_id": "doc-1",
            "page_no": 1,
            "block_ids": ["block-1"],
            "text": text,
            "section": "Diagnosis",
        },
    )()


def _report(text: str):
    return {
        "document_id": "doc-1",
        "mentions": [
            {
                "document_id": "doc-1",
                "chunk_id": "chunk-1",
                "page_no": 1,
                "section": "Diagnosis",
                "raw_name": "Claraia aurita",
                "normalized_name": "Claraia aurita",
                "taxon_level": "species",
                "start": text.find("Claraia aurita"),
                "end": text.find("Claraia aurita") + len("Claraia aurita"),
            },
            {
                "document_id": "doc-1",
                "chunk_id": "chunk-1",
                "page_no": 1,
                "section": "Diagnosis",
                "raw_name": "Monotis",
                "normalized_name": "Monotis",
                "taxon_level": "genus",
                "start": text.find("Monotis"),
                "end": text.find("Monotis") + len("Monotis"),
            },
        ],
    }


def test_sentence_retrieval_routes_ambiguous_unit_to_review():
    text = (
        "Claraia aurita has an ovate shell. "
        "The shell is finely ribbed. "
        "Monotis has a different outline."
    )
    chunk = _chunk(text)
    sentences = build_sentence_index([chunk])
    mentions = build_mention_index(report=_report(text), chunks=[chunk], sentences=sentences)
    retriever = SentenceHybridRetriever(sentences=sentences, embedding_adapter=None)

    results = retriever.retrieve(
        query="Claraia aurita ovate shell Monotis different outline",
        limit=3,
    )
    pack = build_taxon_evidence_pack(
        target_taxon="Claraia aurita",
        taxon_level="species",
        mentions=mentions,
        sentences=sentences,
        retrieval_results=results,
    )

    assert results
    assert pack["units"]
    assert all(unit["role"] != "ambiguous" for unit in pack["units"])
    assert pack["ambiguous_units"]
    assert any("Monotis" in unit["text"] for unit in pack["ambiguous_units"])


def test_sentence_units_carry_paragraph_ids():
    text = "Claraia aurita is ovate.\n\nThe shell is ribbed."
    sentences = build_sentence_index([_chunk(text)])

    assert sentences[0].paragraph_id != sentences[1].paragraph_id
    assert sentences[0].paragraph_id.endswith("paragraph-0001")
    assert sentences[1].paragraph_id.endswith("paragraph-0002")


def test_sentence_semantic_branch_works():
    text = "Claraia aurita has an ovate shell. Monotis is different."
    sentences = build_sentence_index([_chunk(text)])
    retriever = SentenceHybridRetriever(
        sentences=sentences,
        embedding_adapter=_KeywordEmbeddingAdapter(),
    )

    results = retriever.retrieve(
        query="Claraia aurita ovate shell",
        limit=2,
    )

    assert results
    assert results[0].sentence.sentence_id.endswith("sentence-0001")
