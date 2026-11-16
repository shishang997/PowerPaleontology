from __future__ import annotations

import pytest
import json

from powerpaleontology_extraction import parse_taxon_extraction


def _payload() -> dict[str, object]:
    return {
        "record": {
            "scientific_name": "Claraia aurita",
            "taxon_level": "species",
        },
        "evidence": {
            "record.scientific_name": [
                {"chunk_id": "chunk-1", "quote": "Claraia aurita"},
            ],
            "record.taxon_level": [
                {"chunk_id": "chunk-1", "quote": "Claraia aurita"},
            ],
        },
    }


def test_parses_plain_json_response():
    extraction = parse_taxon_extraction(
        '{"record": {}, "evidence": {}}',
        allowed_chunk_ids=set(),
    )

    assert extraction.record.scientific_name is None
    assert extraction.evidence == {}


def test_parses_json_inside_code_fence():
    response = "```json\n" + json.dumps(_payload()) + "\n```"

    extraction = parse_taxon_extraction(
        response,
        allowed_chunk_ids={"chunk-1"},
    )

    assert extraction.record.scientific_name == "Claraia aurita"
    assert extraction.record.taxon_level == "species"


def test_rejects_invalid_json():
    with pytest.raises(ValueError, match="not valid JSON"):
        parse_taxon_extraction("{not json}", allowed_chunk_ids=set())


def test_rejects_unknown_chunk_id():
    response = "```json\n" + json.dumps(_payload()) + "\n```"

    with pytest.raises(ValueError, match="unknown chunk_id"):
        parse_taxon_extraction(response, allowed_chunk_ids={"chunk-2"})
