from __future__ import annotations

import json
from pathlib import Path

from powerpaleontology_core import Block, Chunk, Page, ParsedDocument
from powerpaleontology_document import select_body_region
from powerpaleontology_extraction.rerank import normalise_geo_rerank_result
from powerpaleontology_extraction.mention_location import locate_mentions
from powerpaleontology_extraction.taxon_recognition import (
    parse_taxon_recognition,
    TaxonRecognition,
)
from powerpaleontology_extraction.taxon_scope import TaxonScope


def _document() -> ParsedDocument:
    blocks = [
        Block(block_id="title", page_no=1, text="Title", block_type="heading"),
        Block(block_id="intro", page_no=1, text="Introduction", block_type="heading"),
        Block(block_id="intro-text", page_no=1, text="Intro paragraph", block_type="text"),
        Block(block_id="methods", page_no=1, text="Material and methods", block_type="heading"),
        Block(block_id="study-area", page_no=1, text="Study area", block_type="heading"),
        Block(block_id="references", page_no=1, text="References", block_type="heading"),
    ]
    return ParsedDocument(document_id="doc", source_path="x.pdf", pages=[Page(page_no=1)], blocks=blocks)


def test_body_region_starts_at_heading_after_introduction() -> None:
    region = select_body_region(_document())
    assert region.block_ids == ("methods", "study-area")
    assert "Intro paragraph" not in region.text


def test_body_region_prefers_systematics_heading() -> None:
    blocks = [
        Block(block_id="title", page_no=1, text="Title", block_type="heading"),
        Block(block_id="intro", page_no=1, text="Introduction", block_type="heading"),
        Block(block_id="intro-text", page_no=1, text="Intro paragraph", block_type="text"),
        Block(block_id="methods", page_no=1, text="Material and methods", block_type="heading"),
        Block(block_id="systematics", page_no=1, text="Systematic palaeontology", block_type="heading"),
        Block(block_id="genus", page_no=1, text="Genus Test", block_type="heading"),
        Block(block_id="genus-text", page_no=1, text="Description", block_type="text"),
        Block(block_id="references", page_no=1, text="References", block_type="heading"),
    ]
    document = ParsedDocument(
        document_id="doc",
        source_path="x.pdf",
        pages=[Page(page_no=1)],
        blocks=blocks,
    )

    region = select_body_region(document)

    assert region.block_ids == ("genus", "genus-text")


def test_body_region_falls_back_without_systematics_heading() -> None:
    region = select_body_region(_document())

    assert region.block_ids == ("methods", "study-area")


def test_geo_rerank_rejects_unknown_chunk_ids() -> None:
    scope = TaxonScope(scope_id="scope", document_id="doc", target_verbatim_name="X", target_scientific_name="X", target_chunk_id="c1", chunk_ids=("c1",), anchor_mention_id="m1", chunk_seq_start=0, chunk_seq_end=0)
    result, warnings = normalise_geo_rerank_result({"scope_id": "scope", "reranked_chunks": [{"rank": 1, "chunk_id": "unknown", "confidence": "high"}]}, scope=scope, top_k=5)
    assert result.rerank_fallback is True
    assert any(warning.code == "rerank_unknown_chunk_id" for warning in warnings)


def test_geo_rerank_renormalises_valid_ranks() -> None:
    scope = TaxonScope(scope_id="scope", document_id="doc", target_verbatim_name="X", target_scientific_name="X", target_chunk_id="c1", chunk_ids=("c1", "c2"), anchor_mention_id="m1", chunk_seq_start=0, chunk_seq_end=1)
    result, warnings = normalise_geo_rerank_result({"scope_id": "scope", "reranked_chunks": [{"rank": 1, "chunk_id": "c2", "confidence": "high"}, {"rank": 2, "chunk_id": "c1", "confidence": "medium"}]}, scope=scope, top_k=5)
    assert result.rerank_fallback is False
    assert [(item.rank, item.chunk_id, item.confidence) for item in result.reranked_chunks] == [(1, "c2", "high"), (2, "c1", "medium")]
    assert warnings == []


def test_load_chunks_json_supports_canonical_and_legacy_items(tmp_path: Path) -> None:
    from powerpaleontology_pipeline.channels.geogpt_rerank_fill import (
        _load_chunks_json,
    )

    canonical_item = {
        "chunk_id": "chunk-0",
        "document_id": "doc",
        "chunk_seq": 0,
        "page_no": 1,
        "block_ids": ["block-0"],
        "block_type": "text",
        "section": None,
        "text": "Text",
        "bbox": None,
        "page_spans": [],
    }
    canonical_path = tmp_path / "canonical.json"
    canonical_path.write_text(
        json.dumps({"chunk_items": [canonical_item]}),
        encoding="utf-8",
    )
    chunks, chunk_items = _load_chunks_json(canonical_path)
    assert chunks[0].chunk_id == "chunk-0"
    assert chunk_items[0]["block_type"] == "text"

    legacy_path = tmp_path / "legacy.json"
    legacy_path.write_text(
        json.dumps(
            {
                "chunks": [
                    {
                        "chunk_id": "chunk-0",
                        "document_id": "doc",
                        "chunk_seq": 0,
                        "page_no": 1,
                        "block_ids": ["block-0"],
                        "section": None,
                        "text": "Text",
                    }
                ],
                "chunk_items": [
                    {
                        "chunk_id": "chunk-0",
                        "chunk_seq": 0,
                        "page_no": 1,
                        "block_type": "text",
                        "text": "Text",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    chunks, chunk_items = _load_chunks_json(legacy_path)
    assert chunks[0].document_id == "doc"
    assert chunk_items[0]["block_ids"] == ["block-0"]


def test_target_merge_separates_genus_and_species() -> None:
    chunk_items = [
        {
            "chunk_id": "chunk-0",
            "chunk_seq": 0,
            "text": "Genus ?Nucula Lamarck, 1799",
        },
        {
            "chunk_id": "chunk-1",
            "chunk_seq": 1,
            "text": "?Nucula sp.",
        },
    ]
    response = json.dumps(
        {
            "targets": [
                {
                    "chunk_id": "chunk-0",
                    "verbatim_name": "Genus ?Nucula Lamarck, 1799",
                    "scientific_name": "?Nucula",
                    "taxon_level": "genus",
                    "anchor_chunk_id": "chunk-0",
                },
                {
                    "chunk_id": "chunk-1",
                    "verbatim_name": "?Nucula sp.",
                    "scientific_name": "?Nucula sp.",
                    "taxon_level": "species",
                    "anchor_chunk_id": "chunk-1",
                },
            ],
            "synonymy_and_history": [],
        }
    )

    recognition = parse_taxon_recognition(
        response,
        chunk_items=chunk_items,
        document_id="doc",
        source_path="x.pdf",
    )

    assert [
        (target.scientific_name, target.taxon_level)
        for target in recognition.targets
    ] == [("?Nucula", "genus"), ("?Nucula sp.", "species")]


def test_locate_mentions_prefers_model_anchor_chunk() -> None:
    chunks = [
        Chunk(
            chunk_id="chunk-0",
            document_id="doc",
            page_no=1,
            block_ids=["block-0"],
            text="A very long ordinary paragraph mentions Solemya sp. later.",
        ),
        Chunk(
            chunk_id="chunk-1",
            document_id="doc",
            page_no=1,
            block_ids=["block-1"],
            text="Solemya sp. Fig. 6.",
        ),
    ]
    recognition = TaxonRecognition.model_validate(
        {
            "document_id": "doc",
            "targets": [
                {
                    "chunk_id": "chunk-1",
                    "verbatim_name": "Solemya sp.",
                    "scientific_name": "Solemya sp.",
                    "taxon_level": "species",
                    "anchor_chunk_id": "chunk-1",
                }
            ],
            "synonymy_and_history": [],
            "warnings": [],
        }
    )

    location = locate_mentions(recognition=recognition, chunks=chunks)

    anchor = next(
        mention for mention in location.mentions if mention.is_anchor
    )
    assert anchor.chunk_id == "chunk-1"


def test_locate_mentions_falls_back_to_shortest_chunk() -> None:
    chunks = [
        Chunk(
            chunk_id="chunk-0",
            document_id="doc",
            page_no=1,
            block_ids=["block-0"],
            text="A very long ordinary paragraph mentions Solemya sp. later.",
        ),
        Chunk(
            chunk_id="chunk-1",
            document_id="doc",
            page_no=1,
            block_ids=["block-1"],
            text="Solemya sp. Fig. 6.",
        ),
    ]
    recognition = TaxonRecognition.model_validate(
        {
            "document_id": "doc",
            "targets": [
                {
                    "chunk_id": "chunk-0",
                    "verbatim_name": "Solemya sp.",
                    "scientific_name": "Solemya sp.",
                    "taxon_level": "species",
                    "anchor_chunk_id": "missing",
                }
            ],
            "synonymy_and_history": [],
            "warnings": [],
        }
    )

    location = locate_mentions(
        recognition=recognition,
        chunks=chunks,
        block_types={"chunk-0": "text", "chunk-1": "heading"},
    )

    anchor = next(
        mention for mention in location.mentions if mention.is_anchor
    )
    assert anchor.chunk_id == "chunk-1"
    assert any(
        warning.code == "anchor_chunk_id_not_found"
        for warning in location.warnings
    )
