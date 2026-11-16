from __future__ import annotations

from pathlib import Path

from powerpaleontology_extraction.evaluation import evaluate_extraction_report


def _unit(unit_id: str, text: str, *, target: bool = False, others: list[str] | None = None):
    return {
        "unit_id": unit_id,
        "chunk_id": "chunk-1",
        "sentence_id": unit_id,
        "text": text,
        "target_mention_ids": ["mention-1"] if target else [],
        "other_taxon_names": others or [],
    }


def _result() -> dict:
    units = [
        _unit(
            "unit-target",
            "Claraia aurita has an ovate shell.",
            target=True,
        ),
        _unit(
            "unit-comparison",
            "Claraia aurita differs from Modiolus in rib density.",
            target=True,
            others=["Modiolus"],
        ),
        _unit(
            "unit-other",
            "Modiolus has a different shell outline.",
            others=["Modiolus"],
        ),
    ]
    return {
        "document_id": "doc-1",
        "target_taxon": "Claraia aurita",
        "status": "success",
        "evidence_units": units,
        "evidence_pack": {"units": units},
        "extraction": {
            "record": {
                "scientific_name": "Claraia aurita",
                "taxon_level": "species",
                "descriptions": {
                    "diagnosis": ["An ovate Claraia aurita."],
                    "comparisons": ["Differs from Modiolus."],
                },
            },
            "evidence": {
                "record.scientific_name": [
                    {
                        "chunk_id": "chunk-1",
                        "unit_id": "unit-target",
                        "sentence_id": "unit-target",
                        "quote": "Claraia aurita has an ovate shell.",
                    }
                ],
                "record.descriptions.comparisons": [
                    {
                        "chunk_id": "chunk-1",
                        "unit_id": "unit-comparison",
                        "sentence_id": "unit-comparison",
                        "quote": "Claraia aurita differs from Modiolus in rib density.",
                    }
                ],
                "record.descriptions.diagnosis": [
                    {
                        "chunk_id": "chunk-1",
                        "unit_id": "unit-other",
                        "sentence_id": "unit-other",
                        "quote": "Modiolus has a different shell outline.",
                    }
                ],
            },
        },
    }


def _gold() -> dict:
    return {
        "version": 1,
        "taxa": [
            {
                "document_id": "doc-1",
                "target_taxon": "Claraia aurita",
                "fields": {
                    "record.scientific_name": "Claraia aurita",
                    "record.descriptions.occurrence": ["South China"],
                },
                "evidence_items": [
                    {"unit_id": "unit-target"},
                    {"quote": "This sentence is not in the evidence pack."},
                ],
                "unit_labels": {
                    "unit-target": "relevant",
                    "unit-comparison": "irrelevant",
                },
            }
        ],
    }


def test_evaluation_computes_field_evidence_citation_and_contamination():
    report = {"results": [_result()], "runtime_seconds": 2.0}

    evaluation = evaluate_extraction_report(report, gold=_gold())
    metrics = evaluation["metrics"]

    field = metrics["field_level"]
    assert field["tp"] == 1
    assert field["fp"] == 3
    assert field["fn"] == 1
    assert field["precision"] == 0.25
    assert field["recall"] == 0.5

    recall = metrics["evidence_recall"]
    assert recall["recalled_count"] == 1
    assert recall["expected_count"] == 2
    assert recall["recall"] == 0.5
    assert recall["evidence_pack_recall"] == 0.5

    precision = metrics["evidence_precision"]
    assert precision["type"] == "annotated"
    assert precision["relevant_count"] == 1
    assert precision["irrelevant_count"] == 1
    assert precision["precision"] == 0.5

    validity = metrics["citation_validity"]
    assert validity["total_count"] == 3
    assert validity["valid_count"] == 3
    assert validity["quote_mismatch_count"] == 0
    assert validity["validity"] == 1.0

    contamination = metrics["cross_taxa_contamination"]
    assert contamination["total_count"] == 2
    assert contamination["contaminated_count"] == 1
    assert contamination["contamination_rate"] == 0.5
    assert contamination["comparison_citation_count"] == 1
    assert contamination["comparison_contamination_count"] == 0

    assert metrics["runtime"]["runtime_seconds"] == 2.0
    assert metrics["runtime"]["runtime_seconds_per_selected_taxon"] is None


def test_evaluation_without_gold_reports_audit_only_metrics():
    evaluation = evaluate_extraction_report({"results": [_result()]})

    assert evaluation["coverage"]["gold_matched_result_count"] == 0
    assert evaluation["metrics"]["field_level"]["tp"] == 0
    assert evaluation["metrics"]["field_level"]["precision"] is None
    assert evaluation["metrics"]["evidence_recall"]["expected_count"] == 0
    assert evaluation["metrics"]["citation_validity"]["validity"] == 1.0
    assert any("No gold annotations" in item for item in evaluation["limitations"])


def test_evaluation_proxy_ignores_neutral_units(tmp_path: Path):
    units = [
        _unit("unit-target", "Claraia aurita is ovate.", target=True),
        _unit("unit-neutral", "The sample is from sandstone."),
        _unit("unit-other", "Modiolus is elongated.", others=["Modiolus"]),
    ]
    report = {
        "results": [
            {
                "document_id": "doc-1",
                "target_taxon": "Claraia aurita",
                "status": "success",
                "evidence_units": units,
                "evidence_pack": {"units": units},
            }
        ]
    }

    evaluation = evaluate_extraction_report(report)
    precision = evaluation["metrics"]["evidence_precision"]
    contamination = evaluation["metrics"]["cross_taxa_contamination"]

    assert precision["type"] == "target_anchor_proxy"
    assert precision["relevant_count"] == 1
    assert precision["irrelevant_count"] == 1
    assert precision["unknown_count"] == 1
    assert precision["precision"] == 0.5
    assert contamination["contaminated_count"] == 0
