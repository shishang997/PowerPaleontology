from __future__ import annotations

import pytest
from powerpaleontology_extraction import EvidenceCitation, EvidenceUnit
from powerpaleontology_extraction.parser import parse_taxon_extraction
from powerpaleontology_extraction.schema import TaxonExtraction
from powerpaleontology_extraction.validation import (
    EvidenceValidationError,
    validate_taxon_extraction,
    collect_evidence_validation_warnings,
)


def _extraction(quote: str = "Claraia aurita is ovate."):
    return TaxonExtraction.model_validate(
        {
            "record": {
                "scientific_name": "Claraia aurita",
                "taxon_level": "species",
            },
            "evidence": {
                "record.scientific_name": [
                    {
                        "chunk_id": "chunk-1",
                        "unit_id": "unit-1",
                        "sentence_id": "sentence-1",
                        "quote": quote,
                    }
                ],
                "record.taxon_level": [
                    {
                        "chunk_id": "chunk-1",
                        "unit_id": "unit-1",
                        "sentence_id": "sentence-1",
                        "quote": quote,
                    }
                ],
            },
        }
    )


def _unit(text: str = "Claraia aurita is ovate."):
    return EvidenceUnit(
        unit_id="unit-1",
        document_id="doc-1",
        chunk_id="chunk-1",
        block_ids=("block-1",),
        paragraph_id="chunk-1-paragraph-0001",
        page_no=1,
        section="Diagnosis",
        sentence_id="sentence-1",
        text=text,
        char_start=0,
        char_end=len(text),
        role="direct",
    )


def test_validates_exact_quote_from_evidence_unit():
    assert validate_taxon_extraction(
        _extraction(),
        evidence_units=[_unit()],
        target_taxon="Claraia aurita",
    )


def test_rejects_quote_not_present_in_unit():
    with pytest.raises(EvidenceValidationError, match="quote is not present"):
        validate_taxon_extraction(
            _extraction("Shell is very large."),
            evidence_units=[_unit()],
            target_taxon="Claraia aurita",
        )


def test_rejects_missing_unit_id():
    extraction = TaxonExtraction.model_validate(
        {
            "record": {"scientific_name": "Claraia aurita", "taxon_level": "species"},
            "evidence": {
                "record.scientific_name": [
                    {
                        "chunk_id": "chunk-1",
                        "sentence_id": "sentence-1",
                        "quote": "Claraia aurita is ovate.",
                    }
                ],
                "record.taxon_level": [
                    {
                        "chunk_id": "chunk-1",
                        "sentence_id": "sentence-1",
                        "quote": "Claraia aurita is ovate.",
                    }
                ],
            },
        }
    )

    with pytest.raises(EvidenceValidationError, match="unit_id"):
        validate_taxon_extraction(
            extraction,
            evidence_units=[_unit()],
            target_taxon="Claraia aurita",
        )


def test_rejects_missing_sentence_id():
    extraction = TaxonExtraction.model_validate(
        {
            "record": {"scientific_name": "Claraia aurita", "taxon_level": "species"},
            "evidence": {
                "record.scientific_name": [
                    {
                        "chunk_id": "chunk-1",
                        "unit_id": "unit-1",
                        "quote": "Claraia aurita is ovate.",
                    }
                ],
                "record.taxon_level": [
                    {
                        "chunk_id": "chunk-1",
                        "unit_id": "unit-1",
                        "quote": "Claraia aurita is ovate.",
                    }
                ],
            },
        }
    )

    with pytest.raises(EvidenceValidationError, match="sentence_id"):
        validate_taxon_extraction(
            extraction,
            evidence_units=[_unit()],
            target_taxon="Claraia aurita",
        )


def test_rejects_other_taxon_only_non_comparison_evidence():
    other_unit = EvidenceUnit(
        unit_id="unit-1",
        document_id="doc-1",
        chunk_id="chunk-1",
        block_ids=("block-1",),
        paragraph_id="chunk-1-paragraph-0001",
        page_no=1,
        section="Diagnosis",
        sentence_id="sentence-1",
        text="Monotis has a different outline.",
        char_start=0,
        char_end=33,
        role="comparison",
        other_taxon_names=("Monotis",),
    )
    extraction = TaxonExtraction.model_validate(
        {
            "record": {"scientific_name": "Claraia aurita", "taxon_level": "species"},
            "evidence": {
                "record.scientific_name": [
                    {
                        "chunk_id": "chunk-1",
                        "unit_id": "unit-1",
                        "sentence_id": "sentence-1",
                        "quote": "Monotis has a different outline.",
                    }
                ],
                "record.taxon_level": [
                    {
                        "chunk_id": "chunk-1",
                        "unit_id": "unit-1",
                        "sentence_id": "sentence-1",
                        "quote": "Monotis has a different outline.",
                    }
                ],
            },
        }
    )

    with pytest.raises(EvidenceValidationError, match="other-taxon"):
        validate_taxon_extraction(
            extraction,
            evidence_units=[other_unit],
            target_taxon="Claraia aurita",
        )


def test_repairs_missing_evidence_from_matching_target_unit():
    raw_response = """
    {
      "record": {
        "scientific_name": "Claraia aurita",
        "taxon_level": "species",
        "descriptions": {
          "occurrence": ["Claraia aurita is ovate."]
        }
      }
    }
    """

    extraction = parse_taxon_extraction(
        raw_response,
        evidence_units=[_unit()],
        target_taxon="Claraia aurita",
    )

    assert extraction.record.descriptions.occurrence == ["Claraia aurita is ovate."]
    assert {path for path in extraction.evidence} == {
        "record.scientific_name",
        "record.taxon_level",
        "record.descriptions.occurrence",
    }


def test_collects_low_confidence_comparison_warning():
    other_unit = EvidenceUnit(
        unit_id="unit-1",
        document_id="doc-1",
        chunk_id="chunk-1",
        block_ids=("block-1",),
        paragraph_id="chunk-1-paragraph-0001",
        page_no=1,
        section="Diagnosis",
        sentence_id="sentence-1",
        text="Monotis is larger than the comparison taxon.",
        char_start=0,
        char_end=44,
        role="comparison",
        other_taxon_names=("Monotis",),
    )
    extraction = TaxonExtraction.model_validate(
        {
            "record": {
                "scientific_name": "Claraia aurita",
                "taxon_level": "species",
                "descriptions": {
                    "comparisons": ["Monotis is larger than the comparison taxon."]
                },
            },
            "evidence": {
                "record.scientific_name": [
                    {
                        "chunk_id": "chunk-1",
                        "unit_id": "unit-1",
                        "sentence_id": "sentence-1",
                        "quote": "Claraia aurita is ovate.",
                    }
                ],
                "record.taxon_level": [
                    {
                        "chunk_id": "chunk-1",
                        "unit_id": "unit-1",
                        "sentence_id": "sentence-1",
                        "quote": "Claraia aurita is ovate.",
                    }
                ],
                "record.descriptions.comparisons": [
                    {
                        "chunk_id": "chunk-1",
                        "unit_id": "unit-1",
                        "sentence_id": "sentence-1",
                        "quote": "Monotis is larger than the comparison taxon.",
                    }
                ],
            },
        }
    )

    warnings = collect_evidence_validation_warnings(
        extraction,
        evidence_units=[other_unit],
        target_taxon="Claraia aurita",
    )

    assert len(warnings) == 1
    assert warnings[0].code == "low_confidence_attribution"
    assert warnings[0].field_path == "record.descriptions.comparisons"
