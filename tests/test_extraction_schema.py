from __future__ import annotations

import pytest
from pydantic import ValidationError

from powerpaleontology_extraction import (
    DESCRIPTION_FIELDS,
    EVIDENCE_FIELD_PATHS,
    EXTRACTION_FIELDS,
    TAXON_LEVELS,
    TAXONOMIC_RANKS,
    ExtractionRequest,
    SpeciesExtraction,
    TaxonExtraction,
)


def _valid_record() -> dict[str, object]:
    return {
        "scientific_name": "Claraia aurita",
        "taxon_level": "species",
        "taxonomic_classification": {
            "class": "Bivalvia",
            "order": "Pteriida",
            "genus": "Claraia",
            "species": "Claraia aurita",
        },
        "synonymy": ["Claraia aurita (Smith, 1901)"],
        "descriptions": {
            "type_locality": ["Guizhou, China."],
            "diagnosis": ["Shell ovate and weakly ribbed."],
        },
    }


def _valid_taxon_extraction() -> TaxonExtraction:
    record = SpeciesExtraction.model_validate(_valid_record())
    paths = {
        "record.scientific_name",
        "record.taxon_level",
        "record.taxonomic_classification.class",
        "record.taxonomic_classification.order",
        "record.taxonomic_classification.genus",
        "record.taxonomic_classification.species",
        "record.synonymy",
        "record.descriptions.type_locality",
        "record.descriptions.diagnosis",
    }
    return TaxonExtraction(
        record=record,
        evidence={
            path: ({"chunk_id": "chunk-1", "quote": "Claraia aurita"},)
            for path in paths
        },
    )


def test_schema_exposes_expected_names():
    assert "species" in TAXONOMIC_RANKS
    assert "open_nomenclature" in TAXON_LEVELS
    assert "stratigraphic_and_geographic_range" in DESCRIPTION_FIELDS
    assert "record.taxonomic_classification.genus" in EVIDENCE_FIELD_PATHS
    assert "scientific_name" in EXTRACTION_FIELDS
    assert "synonymy" in EXTRACTION_FIELDS


def test_species_extraction_accepts_partial_data():
    extraction = SpeciesExtraction.model_validate(_valid_record())

    assert extraction.scientific_name == "Claraia aurita"
    assert extraction.taxon_level == "species"
    assert extraction.taxonomic_classification.class_ == "Bivalvia"
    assert extraction.taxonomic_classification.family is None
    assert extraction.synonymy == ["Claraia aurita (Smith, 1901)"]
    assert extraction.descriptions.type_locality == ["Guizhou, China."]
    assert extraction.descriptions.etymology is None
    assert extraction.model_dump()["taxonomic_classification"]["class"] == "Bivalvia"


def test_species_extraction_normalizes_empty_values_to_null():
    extraction = SpeciesExtraction.model_validate(
        {
            "scientific_name": "  ",
            "taxon_level": " ",
            "taxonomic_classification": {
                "phylum": " ",
            },
            "synonymy": ["", "   "],
            "descriptions": {
                "diagnosis": ["", "   "],
            },
        }
    )

    assert extraction.scientific_name is None
    assert extraction.taxon_level is None
    assert extraction.taxonomic_classification.phylum is None
    assert extraction.synonymy is None
    assert extraction.descriptions.diagnosis is None


def test_species_extraction_rejects_unknown_fields():
    with pytest.raises(ValidationError):
        SpeciesExtraction.model_validate(
            {
                "invented_field": "must not exist",
            }
        )


def test_extraction_request_validates_and_normalizes_fields():
    request = ExtractionRequest.model_validate(
        {
            "target_taxon": " Claraia aurita ",
            "document_id": " document-001 ",
            "top_k": 5,
            "filters": {"section": "Systematic palaeontology"},
            "fields": [" scientific_name ", "", "diagnosis", "scientific_name"],
        }
    )

    assert request.target_taxon == "Claraia aurita"
    assert request.document_id == "document-001"
    assert request.top_k == 5
    assert request.filters == {"section": "Systematic palaeontology"}
    assert request.fields == ("scientific_name", "diagnosis")


def test_extraction_request_rejects_unsupported_fields():
    with pytest.raises(ValidationError):
        ExtractionRequest.model_validate(
            {
                "target_taxon": "Claraia aurita",
                "document_id": "document-001",
                "fields": ["invented_field"],
            }
        )


def test_taxon_extraction_validates_complete_evidence():
    extraction = _valid_taxon_extraction()

    assert extraction.record.scientific_name == "Claraia aurita"
    assert set(extraction.evidence) == {
        "record.scientific_name",
        "record.taxon_level",
        "record.taxonomic_classification.class",
        "record.taxonomic_classification.order",
        "record.taxonomic_classification.genus",
        "record.taxonomic_classification.species",
        "record.synonymy",
        "record.descriptions.type_locality",
        "record.descriptions.diagnosis",
    }


def test_taxon_extraction_rejects_missing_evidence():
    extraction = _valid_taxon_extraction()
    payload = extraction.model_dump()
    del payload["evidence"]["record.scientific_name"]

    with pytest.raises(ValidationError, match="missing evidence"):
        TaxonExtraction.model_validate(payload)


def test_taxon_extraction_rejects_unknown_chunk_ids():
    extraction = _valid_taxon_extraction()

    with pytest.raises(ValueError, match="unknown chunk_id"):
        extraction.validate_allowed_chunk_ids({"chunk-2"})


def test_evidence_citation_rejects_empty_values():
    with pytest.raises(ValidationError):
        TaxonExtraction(
            record=SpeciesExtraction.model_validate({}),
            evidence={
                "record.scientific_name": ({"chunk_id": "", "quote": "Claraia"},),
            },
        )
