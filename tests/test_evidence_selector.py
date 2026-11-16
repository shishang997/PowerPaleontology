from __future__ import annotations

import pytest
from powerpaleontology_extraction import (
    build_mention_index,
    build_sentence_index,
    build_taxon_evidence_pack,
)


def _chunk(text: str, chunk_id: str = "chunk-1"):
    return type(
        "Chunk",
        (),
        {
            "chunk_id": chunk_id,
            "document_id": "doc-1",
            "page_no": 1,
            "block_ids": ["block-1"],
            "text": text,
            "section": "Systematic descriptions",
        },
    )()


def _report(text: str):
    start = text.find("Claraia")
    report = {
        "document_id": "doc-1",
        "mentions": [
            {
                "document_id": "doc-1",
                "chunk_id": "chunk-1",
                "page_no": 1,
                "section": "Systematic descriptions",
                "raw_name": "Claraia",
                "normalized_name": "Claraia",
                "taxon_level": "genus",
                "start": start,
                "end": start + len("Claraia"),
            }
        ],
    }
    other_start = text.find("Monotis")
    if other_start != -1:
        report["mentions"].append(
            {
                "document_id": "doc-1",
                "chunk_id": "chunk-1",
                "page_no": 1,
                "section": "Systematic descriptions",
                "raw_name": "Monotis",
                "normalized_name": "Monotis",
                "taxon_level": "genus",
                "start": other_start,
                "end": other_start + len("Monotis"),
            }
        )
    return report


def test_builds_mention_index_and_target_evidence_pack():
    text = "Claraia aurita is ovate. Another sentence follows. Monotis is different."
    chunk = _chunk(text)
    report = _report(text)
    sentences = build_sentence_index([chunk])
    mentions = build_mention_index(report=report, chunks=[chunk], sentences=sentences)

    assert len(sentences) == 3
    assert len(mentions) == 2
    assert mentions[0].sentence_id.endswith("sentence-0001")

    pack = build_taxon_evidence_pack(
        target_taxon="Claraia",
        taxon_level="genus",
        mentions=mentions,
        sentences=sentences,
        context_radius=1,
    )

    roles = [unit["role"] for unit in pack["units"]]
    assert roles == ["direct", "section_context"]
    assert pack["unit_count"] == 2
    assert all(unit["target_mention_ids"] for unit in pack["units"] if unit["role"] == "direct")


def test_species_target_does_not_match_genus_mention():
    text = "Genus Claraia Bittner, 1901. Claraia concentrica is ovate."
    chunk = _chunk(text)
    start = text.find("Claraia")
    species_start = text.find("Claraia concentrica")
    report = {
        "document_id": "doc-1",
        "mentions": [
            {
                "document_id": "doc-1",
                "chunk_id": "chunk-1",
                "page_no": 1,
                "section": "Systematic descriptions",
                "raw_name": "Claraia",
                "normalized_name": "Claraia",
                "taxon_level": "genus",
                "start": start,
                "end": start + len("Claraia"),
            },
            {
                "document_id": "doc-1",
                "chunk_id": "chunk-1",
                "page_no": 1,
                "section": "Systematic descriptions",
                "raw_name": "Claraia concentrica",
                "normalized_name": "Claraia concentrica",
                "taxon_level": "species",
                "start": species_start,
                "end": species_start + len("Claraia concentrica"),
            },
        ],
    }
    sentences = build_sentence_index([chunk])
    mentions = build_mention_index(report=report, chunks=[chunk], sentences=sentences)

    pack = build_taxon_evidence_pack(
        target_taxon="Claraia concentrica",
        taxon_level="species",
        mentions=mentions,
        sentences=sentences,
        context_radius=0,
    )

    direct_units = [unit for unit in pack["units"] if unit["role"] == "direct"]
    assert len(direct_units) == 1
    assert direct_units[0]["text"] == "Claraia concentrica is ovate."
    assert direct_units[0]["target_mention_ids"]


def test_rejects_negative_context_radius():
    with pytest.raises(ValueError, match="context_radius"):
        build_taxon_evidence_pack(
            target_taxon="Claraia",
            taxon_level="genus",
            mentions=[],
            sentences=[],
            context_radius=-1,
        )


def test_expands_to_same_paragraph_and_section_context():
    first_text = "Claraia aurita is ovate."
    second_text = "The shell is finely ribbed."
    first_chunk = _chunk(first_text, "chunk-1")
    second_chunk = _chunk(second_text, "chunk-2")
    report = _report(first_text)
    sentences = build_sentence_index([first_chunk, second_chunk])
    mentions = build_mention_index(
        report=report,
        chunks=[first_chunk, second_chunk],
        sentences=sentences,
    )

    pack = build_taxon_evidence_pack(
        target_taxon="Claraia",
        taxon_level="genus",
        mentions=mentions,
        sentences=sentences,
        context_radius=0,
        include_paragraph_context=True,
        include_section_context=True,
    )

    assert [unit["role"] for unit in pack["units"]] == ["direct", "section_context"]
    assert pack["unit_count"] == 2

    anchored_only = build_taxon_evidence_pack(
        target_taxon="Claraia",
        taxon_level="genus",
        mentions=mentions,
        sentences=sentences,
        context_radius=0,
        include_paragraph_context=False,
        include_section_context=False,
    )

    assert [unit["role"] for unit in anchored_only["units"]] == ["direct"]
