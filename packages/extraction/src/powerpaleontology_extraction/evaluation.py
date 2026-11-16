from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal


FIELD_MATCH_MODE = Literal["exact", "contains"]

_WHITESPACE_PATTERN = re.compile(r"\s+")


def _normalized(value: Any) -> str:
    """把任意 JSON 值转成可稳定比较的规范化文本。"""

    if value is None:
        return ""
    if isinstance(value, str):
        rendered = value
    elif isinstance(value, (dict, list, tuple)):
        rendered = json.dumps(value, ensure_ascii=False, sort_keys=True)
    else:
        rendered = str(value)
    return _WHITESPACE_PATTERN.sub(" ", rendered).strip().casefold()


def _values(value: Any) -> list[Any]:
    """把 schema 中的标量和数组字段统一成可比较的值列表。"""

    if value is None:
        return []
    if isinstance(value, list):
        return [item for item in value if item is not None and _normalized(item)]
    return [value]


def _flatten_record(record: Mapping[str, Any] | None) -> dict[str, Any]:
    """把 SpeciesExtraction JSON 展开成 schema 的 evidence field paths。"""

    if not record:
        return {}

    flattened: dict[str, Any] = {}
    for key in ("scientific_name", "taxon_level", "synonymy"):
        if record.get(key) is not None:
            flattened[f"record.{key}"] = record[key]

    classification = record.get("taxonomic_classification")
    if isinstance(classification, dict):
        for key, value in classification.items():
            if value is not None:
                flattened[f"record.taxonomic_classification.{key}"] = value

    descriptions = record.get("descriptions")
    if isinstance(descriptions, dict):
        for key, value in descriptions.items():
            if value is not None:
                flattened[f"record.descriptions.{key}"] = value

    return flattened


def _ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _prf(tp: int, fp: int, fn: int) -> dict[str, int | float | None]:
    precision = _ratio(tp, tp + fp)
    recall = _ratio(tp, tp + fn)
    denominator = (precision or 0.0) + (recall or 0.0)
    return {
        "precision": precision,
        "recall": recall,
        "f1": 2 * precision * recall / denominator if denominator else None,
        "tp": tp,
        "fp": fp,
        "fn": fn,
    }


def _matches(left: Any, right: Any, mode: FIELD_MATCH_MODE) -> bool:
    left_text = _normalized(left)
    right_text = _normalized(right)
    if mode == "contains":
        return left_text in right_text or right_text in left_text
    return left_text == right_text


def _matched_count(
    predicted: Sequence[Any],
    expected: Sequence[Any],
    mode: FIELD_MATCH_MODE,
) -> int:
    """执行一对一贪心匹配，避免重复预测值提高 precision。"""

    expected_values = list(expected)
    matched = 0
    for prediction in predicted:
        for index, expectation in enumerate(expected_values):
            if _matches(prediction, expectation, mode):
                matched += 1
                expected_values.pop(index)
                break
    return matched


def _field_metrics(
    predicted_fields: Mapping[str, Any],
    expected_fields: Mapping[str, Any],
    mode: FIELD_MATCH_MODE,
) -> tuple[dict[str, Any], dict[str, int]]:
    """计算字段级 P/R/F1；返回明细和用于全局聚合的 tp/fp/fn。"""

    details: dict[str, Any] = {}
    totals = {"tp": 0, "fp": 0, "fn": 0}

    for field_path in sorted(set(predicted_fields) | set(expected_fields)):
        predicted = _values(predicted_fields.get(field_path))
        expected = _values(expected_fields.get(field_path))
        matched = _matched_count(predicted, expected, mode)
        tp = matched
        fp = len(predicted) - matched
        fn = len(expected) - matched
        totals["tp"] += tp
        totals["fp"] += fp
        totals["fn"] += fn
        details[field_path] = {
            "predicted_count": len(predicted),
            "expected_count": len(expected),
            **_prf(tp, fp, fn),
        }

    return details, totals


def _unit_is_target(unit: Mapping[str, Any], target_taxon: str) -> bool:
    return bool(unit.get("target_mention_ids")) or (
        _normalized(target_taxon) in _normalized(unit.get("text", ""))
    )


def _unit_mentions_other_taxon(unit: Mapping[str, Any]) -> bool:
    normalized_text = _normalized(unit.get("text", ""))
    return any(_normalized(name) in normalized_text for name in unit.get("other_taxon_names", []))


def _classify_unit(unit: Mapping[str, Any], target_taxon: str) -> str:
    if _unit_is_target(unit, target_taxon):
        return "target"
    if _unit_mentions_other_taxon(unit):
        return "other_taxon_only"
    return "neutral"


def _evidence_precision(
    units: Sequence[Mapping[str, Any]],
    target_taxon: str,
    labels: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """计算 evidence precision；无标注时返回 target-anchor proxy。"""

    relevant = 0
    irrelevant = 0
    unknown = 0
    annotated = labels is not None

    for unit in units:
        unit_id = str(unit.get("unit_id", ""))
        label = str(labels.get(unit_id, "")).casefold() if labels else ""
        if label in {"relevant", "correct", "true"}:
            relevant += 1
            continue
        if label in {"irrelevant", "incorrect", "false"}:
            irrelevant += 1
            continue

        classification = _classify_unit(unit, target_taxon)
        if not annotated and classification == "target":
            relevant += 1
        elif not annotated and classification == "other_taxon_only":
            irrelevant += 1
        else:
            unknown += 1

    return {
        "type": "annotated" if annotated else "target_anchor_proxy",
        "precision": _ratio(relevant, relevant + irrelevant),
        "relevant_count": relevant,
        "irrelevant_count": irrelevant,
        "unknown_count": unknown,
        "total_count": len(units),
    }


def _unit_matches_evidence(
    evidence_item: Mapping[str, Any],
    units: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    """按 unit_id 或原文 quote 判断金标注证据是否被送入模型。"""

    unit_id = str(evidence_item.get("unit_id", ""))
    quote = _normalized(evidence_item.get("quote", ""))
    if unit_id:
        direct = next((unit for unit in units if str(unit.get("unit_id")) == unit_id), None)
        if direct is not None:
            return direct

    if quote:
        return next(
            (
                unit
                for unit in units
                if quote in _normalized(unit.get("text", ""))
            ),
            None,
        )
    return None


def _gold_evidence_items(gold_taxon: Mapping[str, Any]) -> list[dict[str, Any]]:
    """兼容 unit_id、unit_id 数组和完整 evidence item 三种轻量标注。"""

    items: list[dict[str, Any]] = []
    for item in gold_taxon.get("evidence_items", []):
        if isinstance(item, dict):
            items.append(dict(item))

    for item in gold_taxon.get("evidence_units", []):
        if isinstance(item, dict):
            items.append(dict(item))
        elif item is not None:
            items.append({"unit_id": str(item)})

    evidence_by_field = gold_taxon.get("evidence_by_field")
    if isinstance(evidence_by_field, dict):
        for field_path, field_items in evidence_by_field.items():
            if not isinstance(field_items, list):
                continue
            for item in field_items:
                if isinstance(item, dict):
                    items.append({"field_path": field_path, **item})
                elif item is not None:
                    items.append({"field_path": field_path, "unit_id": str(item)})

    return items


def _evidence_recall(
    prompt_units: Sequence[Mapping[str, Any]],
    pack_units: Sequence[Mapping[str, Any]],
    gold_items: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """评估正确证据是否进入 prompt，以及是否至少进入了完整 evidence pack。"""

    prompt_hits = 0
    pack_hits = 0
    prompt_field_hits: dict[str, int] = {}
    prompt_field_total: dict[str, int] = {}
    misses: list[dict[str, Any]] = []

    for item in gold_items:
        field_path = str(item.get("field_path", ""))
        if field_path:
            prompt_field_total[field_path] = prompt_field_total.get(field_path, 0) + 1
        if _unit_matches_evidence(item, prompt_units) is not None:
            prompt_hits += 1
            if field_path:
                prompt_field_hits[field_path] = prompt_field_hits.get(field_path, 0) + 1
        else:
            misses.append(
                {
                    "field_path": field_path or None,
                    "unit_id": item.get("unit_id"),
                    "quote": item.get("quote"),
                }
            )
        if _unit_matches_evidence(item, pack_units) is not None:
            pack_hits += 1

    field_details = {
        field_path: {
            "recall": _ratio(
                prompt_field_hits.get(field_path, 0),
                prompt_field_total[field_path],
            ),
            "recalled_count": prompt_field_hits.get(field_path, 0),
            "expected_count": prompt_field_total[field_path],
        }
        for field_path in sorted(prompt_field_total)
    }
    return {
        "recall": _ratio(prompt_hits, len(gold_items)),
        "evidence_pack_recall": _ratio(pack_hits, len(gold_items)),
        "recalled_count": prompt_hits,
        "evidence_pack_recalled_count": pack_hits,
        "expected_count": len(gold_items),
        "field_details": field_details,
        "misses": misses,
    }


def _citation_validity(
    result: Mapping[str, Any],
    units_by_id: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """复算 unit_id、chunk_id、sentence_id 和 quote 的引用一致性。"""

    extraction = result.get("extraction") or {}
    evidence = extraction.get("evidence") or {}
    total = 0
    valid = 0
    missing_unit = 0
    chunk_mismatch = 0
    sentence_mismatch = 0
    quote_mismatch = 0
    invalid_examples: list[dict[str, Any]] = []

    for field_path, citations in evidence.items():
        for citation in citations:
            if not isinstance(citation, dict):
                continue
            total += 1
            unit = units_by_id.get(str(citation.get("unit_id", "")))
            unit_chunk = str(unit.get("chunk_id", "")) if unit else None
            unit_sentence = str(unit.get("sentence_id", "")) if unit else None

            chunk_ok = unit is not None and citation.get("chunk_id") == unit_chunk
            sentence_ok = unit is not None and citation.get("sentence_id") == unit_sentence
            quote_ok = unit is not None and _normalized(citation.get("quote", "")) in _normalized(
                unit.get("text", "")
            )
            is_valid = chunk_ok and sentence_ok and quote_ok
            valid += is_valid
            missing_unit += unit is None
            chunk_mismatch += not chunk_ok
            sentence_mismatch += not sentence_ok
            quote_mismatch += not quote_ok
            if not is_valid and len(invalid_examples) < 20:
                invalid_examples.append(
                    {
                        "field_path": field_path,
                        "unit_id": citation.get("unit_id"),
                        "chunk_id": citation.get("chunk_id"),
                        "sentence_id": citation.get("sentence_id"),
                        "quote": citation.get("quote"),
                    }
                )

    return {
        "validity": _ratio(valid, total),
        "valid_count": valid,
        "invalid_count": total - valid,
        "total_count": total,
        "missing_unit_count": missing_unit,
        "chunk_mismatch_count": chunk_mismatch,
        "sentence_mismatch_count": sentence_mismatch,
        "quote_mismatch_count": quote_mismatch,
        "invalid_examples": invalid_examples,
    }


def _citation_contamination(
    result: Mapping[str, Any],
    units_by_id: Mapping[str, Mapping[str, Any]],
    target_taxon: str,
) -> dict[str, Any]:
    """非 comparison 字段引用 other-taxon-only 证据时计为污染。"""

    extraction = result.get("extraction") or {}
    evidence = extraction.get("evidence") or {}
    total = 0
    contaminated = 0
    comparison_total = 0
    comparison_contaminated = 0
    examples: list[dict[str, Any]] = []

    for field_path, citations in evidence.items():
        is_comparison = field_path == "record.descriptions.comparisons"
        for citation in citations:
            if not isinstance(citation, dict):
                continue
            unit = units_by_id.get(str(citation.get("unit_id", "")))
            if unit is None:
                continue

            is_contaminated = _classify_unit(unit, target_taxon) == "other_taxon_only"
            total += 1
            contaminated += is_contaminated
            if is_comparison:
                comparison_total += 1
                comparison_contaminated += is_contaminated
            elif is_contaminated and len(examples) < 20:
                examples.append(
                    {
                        "field_path": field_path,
                        "unit_id": unit.get("unit_id"),
                        "other_taxon_names": list(unit.get("other_taxon_names", [])),
                        "quote": citation.get("quote"),
                    }
                )

    non_comparison_total = total - comparison_total
    non_comparison_contaminated = contaminated - comparison_contaminated
    return {
        "contamination_rate": _ratio(non_comparison_contaminated, non_comparison_total),
        "contaminated_count": non_comparison_contaminated,
        "total_count": non_comparison_total,
        "comparison_citation_count": comparison_total,
        "comparison_contamination_count": comparison_contaminated,
        "comparison_contamination_rate": _ratio(
            comparison_contaminated,
            comparison_total,
        ),
        "all_citation_contamination_rate": _ratio(contaminated, total),
        "examples": examples,
    }


def evaluate_extraction_report(
    report: Mapping[str, Any],
    *,
    gold: Mapping[str, Any] | None = None,
    field_match: FIELD_MATCH_MODE = "exact",
) -> dict[str, Any]:
    """评估 full_extraction 报告；gold 可选但建议用于正式准确率。"""

    if field_match not in {"exact", "contains"}:
        raise ValueError("field_match must be 'exact' or 'contains'")

    gold_taxa = gold.get("taxa", []) if gold else []
    gold_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for item in gold_taxa:
        if not isinstance(item, dict):
            continue
        key = (
            _normalized(item.get("document_id", "")),
            _normalized(item.get("target_taxon", "")),
        )
        gold_by_key[key] = item

    field_details_by_taxon: list[dict[str, Any]] = []
    field_totals = {"tp": 0, "fp": 0, "fn": 0}
    evidence_precision_counts = {
        "relevant": 0,
        "irrelevant": 0,
        "unknown": 0,
        "total": 0,
    }
    evidence_recall_totals = {"prompt": 0, "pack": 0, "expected": 0}
    citation_totals = {
        "valid": 0,
        "invalid": 0,
        "missing_unit": 0,
        "chunk_mismatch": 0,
        "sentence_mismatch": 0,
        "quote_mismatch": 0,
    }
    contamination_totals = {
        "non_comparison": 0,
        "non_comparison_contaminated": 0,
        "comparison": 0,
        "comparison_contaminated": 0,
    }
    taxon_details: list[dict[str, Any]] = []

    results = report.get("results", [])
    for result in results:
        if not isinstance(result, dict):
            continue
        target_taxon = str(result.get("target_taxon", ""))
        document_id = str(result.get("document_id", ""))
        prompt_units = [
            item for item in result.get("evidence_units", []) if isinstance(item, dict)
        ]
        pack_payload = result.get("evidence_pack") or {}
        pack_units = [
            item for item in pack_payload.get("units", []) if isinstance(item, dict)
        ]
        units_by_id = {str(item.get("unit_id")): item for item in prompt_units}
        labels = gold_by_key.get(
            (_normalized(document_id), _normalized(target_taxon)), {}
        ).get("unit_labels")

        precision = _evidence_precision(prompt_units, target_taxon, labels)
        evidence_precision_counts["relevant"] += precision["relevant_count"]
        evidence_precision_counts["irrelevant"] += precision["irrelevant_count"]
        evidence_precision_counts["unknown"] += precision["unknown_count"]
        evidence_precision_counts["total"] += precision["total_count"]

        validity = _citation_validity(result, units_by_id)
        contamination = _citation_contamination(result, units_by_id, target_taxon)
        citation_totals["valid"] += validity["valid_count"]
        citation_totals["invalid"] += validity["invalid_count"]
        citation_totals["missing_unit"] += validity["missing_unit_count"]
        citation_totals["chunk_mismatch"] += validity["chunk_mismatch_count"]
        citation_totals["sentence_mismatch"] += validity["sentence_mismatch_count"]
        citation_totals["quote_mismatch"] += validity["quote_mismatch_count"]
        contamination_totals["non_comparison"] += contamination["total_count"]
        contamination_totals["non_comparison_contaminated"] += contamination["contaminated_count"]
        contamination_totals["comparison"] += contamination["comparison_citation_count"]
        contamination_totals["comparison_contaminated"] += contamination["comparison_contamination_count"]

        gold_taxon = gold_by_key.get(
            (_normalized(document_id), _normalized(target_taxon))
        )
        if gold_taxon is None:
            taxon_details.append(
                {
                    "document_id": document_id,
                    "target_taxon": target_taxon,
                    "status": result.get("status"),
                    "gold_matched": False,
                    "evidence_precision": precision,
                    "citation_validity": validity,
                    "cross_taxa_contamination": contamination,
                }
            )
            continue

        predicted_fields = _flatten_record((result.get("extraction") or {}).get("record"))
        expected_fields = {
            key: value
            for key, value in (gold_taxon.get("fields") or {}).items()
            if value is not None
        }
        details, totals = _field_metrics(predicted_fields, expected_fields, field_match)
        field_totals["tp"] += totals["tp"]
        field_totals["fp"] += totals["fp"]
        field_totals["fn"] += totals["fn"]

        gold_items = _gold_evidence_items(gold_taxon)
        recall = _evidence_recall(prompt_units, pack_units, gold_items)
        evidence_recall_totals["prompt"] += recall["recalled_count"]
        evidence_recall_totals["pack"] += recall["evidence_pack_recalled_count"]
        evidence_recall_totals["expected"] += recall["expected_count"]

        taxon_details.append(
            {
                "document_id": document_id,
                "target_taxon": target_taxon,
                "status": result.get("status"),
                "gold_matched": True,
                "field_details": details,
                "evidence_recall": recall,
                "evidence_precision": precision,
                "citation_validity": validity,
                "cross_taxa_contamination": contamination,
            }
        )
        field_details_by_taxon.append(
            {
                "target_taxon": target_taxon,
                "field_details": details,
            }
        )

    success_count = sum(result.get("status") == "success" for result in results if isinstance(result, dict))
    failure_count = sum(result.get("status") == "failure" for result in results if isinstance(result, dict))
    overall_field_metrics = _prf(**field_totals)
    runtime = report.get("runtime_seconds")
    selected_taxon_count = report.get("selected_taxon_count")
    runtime_per_taxon = (
        runtime / selected_taxon_count
        if isinstance(runtime, (int, float))
        and isinstance(selected_taxon_count, int)
        and selected_taxon_count > 0
        else None
    )

    limitations: list[str] = []
    if gold is None:
        limitations.append(
            "No gold annotations were supplied; field precision/recall and "
            "evidence recall are unavailable."
        )
    elif not evidence_recall_totals["expected"]:
        limitations.append("Gold annotations contained no evidence items.")
    if evidence_precision_counts["unknown"]:
        limitations.append(
            "Some evidence units were neither target-anchored nor annotated; "
            "precision is a conservative proxy and excludes unknown units."
        )

    return {
        "version": 1,
        "extraction_path": report.get("discovered_report_path"),
        "field_match": field_match,
        "coverage": {
            "result_count": len(results),
            "success_count": success_count,
            "failure_count": failure_count,
            "gold_taxon_count": len(gold_taxa),
            "gold_matched_result_count": len(
                [item for item in taxon_details if item["gold_matched"]]
            ),
            "human_review_count": len(report.get("human_review_results", [])),
        },
        "metrics": {
            "field_level": overall_field_metrics,
            "evidence_recall": {
                "recall": _ratio(
                    evidence_recall_totals["prompt"],
                    evidence_recall_totals["expected"],
                ),
                "evidence_pack_recall": _ratio(
                    evidence_recall_totals["pack"],
                    evidence_recall_totals["expected"],
                ),
                "recalled_count": evidence_recall_totals["prompt"],
                "evidence_pack_recalled_count": evidence_recall_totals["pack"],
                "expected_count": evidence_recall_totals["expected"],
            },
            "evidence_precision": {
                "type": "annotated" if gold is not None else "target_anchor_proxy",
                "precision": _ratio(
                    evidence_precision_counts["relevant"],
                    evidence_precision_counts["relevant"]
                    + evidence_precision_counts["irrelevant"],
                ),
                "relevant_count": evidence_precision_counts["relevant"],
                "irrelevant_count": evidence_precision_counts["irrelevant"],
                "unknown_count": evidence_precision_counts["unknown"],
                "total_count": evidence_precision_counts["total"],
            },
            "citation_validity": {
                "validity": _ratio(
                    citation_totals["valid"],
                    citation_totals["valid"] + citation_totals["invalid"],
                ),
                "total_count": citation_totals["valid"] + citation_totals["invalid"],
                "valid_count": citation_totals["valid"],
                "invalid_count": citation_totals["invalid"],
                "missing_unit_count": citation_totals["missing_unit"],
                "chunk_mismatch_count": citation_totals["chunk_mismatch"],
                "sentence_mismatch_count": citation_totals["sentence_mismatch"],
                "quote_mismatch_count": citation_totals["quote_mismatch"],
                **citation_totals,
            },
            "cross_taxa_contamination": {
                "contamination_rate": _ratio(
                    contamination_totals["non_comparison_contaminated"],
                    contamination_totals["non_comparison"],
                ),
                "contaminated_count": contamination_totals["non_comparison_contaminated"],
                "total_count": contamination_totals["non_comparison"],
                "comparison_citation_count": contamination_totals["comparison"],
                "comparison_contamination_count": contamination_totals[
                    "comparison_contaminated"
                ],
                "comparison_contamination_rate": _ratio(
                    contamination_totals["comparison_contaminated"],
                    contamination_totals["comparison"],
                ),
            },
            "runtime": {
                "runtime_seconds": runtime,
                "runtime_seconds_per_selected_taxon": runtime_per_taxon,
            },
        },
        "limitations": limitations,
        "taxa": taxon_details,
    }
