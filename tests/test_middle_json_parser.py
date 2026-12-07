from __future__ import annotations

import json
from pathlib import Path

from powerpaleontology_document import (
    build_chunks,
    parse_document_json,
    select_body_region,
)


def _middle_json() -> dict:
    return {
        "pages": [
            {
                "page_idx": 0,
                "blocks": [
                    {
                        "type": "doc_title",
                        "index": 0,
                        "bbox": [0.1, 0.1, 0.9, 0.2],
                        "content": [
                            {"type": "text", "content": "Document title"}
                        ],
                    },
                    {
                        "type": "paragraph_title",
                        "index": 1,
                        "bbox": [0.1, 0.3, 0.4, 0.4],
                        "content": [
                            {"type": "text", "content": "Introduction"}
                        ],
                    },
                    {
                        "type": "text",
                        "index": 2,
                        "bbox": [0.1, 0.5, 0.9, 0.6],
                        "content": [
                            {"type": "text", "content": "Repeated locality"}
                        ],
                    },
                    {
                        "type": "paragraph_title",
                        "index": 3,
                        "bbox": [0.1, 0.7, 0.4, 0.8],
                        "content": [
                            {"type": "text", "content": "Systematic palaeontology"}
                        ],
                    },
                    {
                        "type": "paragraph_title",
                        "index": 4,
                        "bbox": [0.1, 0.8, 0.4, 0.9],
                        "content": [{"type": "text", "content": "Genus Test"}],
                    },
                    {
                        "type": "text",
                        "index": 5,
                        "bbox": [0.1, 0.9, 0.9, 1.0],
                        "content": [{"type": "text", "content": "Description"}],
                    },
                ],
            },
            {
                "page_idx": 1,
                "blocks": [
                    {
                        "type": "text",
                        "index": 0,
                        "bbox": [0.1, 0.1, 0.9, 0.2],
                        "content": [
                            {"type": "text", "content": "Repeated locality"}
                        ],
                    },
                    {
                        "type": "paragraph_title",
                        "index": 1,
                        "bbox": [0.1, 0.3, 0.4, 0.4],
                        "content": [{"type": "text", "content": "References"}],
                    },
                ],
            },
        ],
        "extensions": {
            "docvortex_layout": {
                "pages": [
                    {"page_idx": 0, "width_pt": 600, "height_pt": 800},
                    {"page_idx": 1, "width_pt": 600, "height_pt": 800},
                ]
            }
        },
    }


def test_parse_document_json_preserves_repeated_block_provenance(
    tmp_path: Path,
) -> None:
    json_path = tmp_path / "6.json"
    json_path.write_text(
        json.dumps(_middle_json(), ensure_ascii=False),
        encoding="utf-8",
    )

    document = parse_document_json(json_path)

    assert document.title == "Document title"
    assert [page.page_no for page in document.pages] == [1, 2]
    assert len(document.blocks) == 7
    repeated = [block for block in document.blocks if block.text == "Repeated locality"]
    assert [block.page_no for block in repeated] == [1, 2]
    assert repeated[0].bbox is not None
    assert repeated[1].bbox is not None
    assert repeated[0].bbox != repeated[1].bbox
    assert repeated[0].block_id != repeated[1].block_id


def test_parsed_middle_json_supports_existing_chunking(tmp_path: Path) -> None:
    json_path = tmp_path / "6.json"
    json_path.write_text(
        json.dumps(_middle_json(), ensure_ascii=False),
        encoding="utf-8",
    )

    document = parse_document_json(json_path)
    region = select_body_region(document)
    chunks, serialized = build_chunks(document, region)

    assert [chunk.text for chunk in chunks] == [
        "Genus Test",
        "Description",
        "Repeated locality",
    ]
    assert [item["page_no"] for item in serialized] == [1, 1, 2]
