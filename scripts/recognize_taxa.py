from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from hashlib import sha256
from typing import Any, Protocol

from powerpaleontology_extraction import (
    RecognitionWarning,
    TaxonRecognition,
    TaxonRecognitionParseError,
    build_chunk_classification_prompt,
    build_formal_taxon_prompt,
    build_target_review_prompt,
    extract_taxon_recognition_json_text,
    parse_chunk_classification,
    parse_target_review,
    parse_taxon_recognition,
)


MAX_RECOGNITION_PROMPT_CHARS = 8_000
MAX_STAGE3_PROMPT_CHARS = 12_000
_STAGE3_PREVIOUS_CONTEXT_CHUNKS = 1
_STAGE3_NEXT_CONTEXT_CHUNKS = 4
_STAGE3_MAX_OCCURRENCES_PER_CANDIDATE = 3

class GeoGPTCompleter(Protocol):
    def complete(self, prompt: str) -> str: ...


def _batch_by_prompt(
    chunk_items: Sequence[Mapping[str, Any]],
    build_prompt,
) -> list[list[Mapping[str, Any]]]:
    batches: list[list[Mapping[str, Any]]] = []
    current_batch: list[Mapping[str, Any]] = []
    for item in chunk_items:
        candidate = [*current_batch, item]
        if current_batch and len(build_prompt(candidate)) > MAX_RECOGNITION_PROMPT_CHARS:
            batches.append(current_batch)
            current_batch = [item]
        else:
            current_batch = candidate
    if current_batch:
        batches.append(current_batch)
    return batches


def _parse_json_payload(raw_response: str) -> dict[str, Any]:
    payload = json.loads(
        extract_taxon_recognition_json_text(raw_response),
        strict=False,
    )
    if not isinstance(payload, dict):
        raise TaxonRecognitionParseError("model response must be a JSON object")
    return payload


def _complete_payload(
    *,
    geogpt_adapter: GeoGPTCompleter,
    prompt: str,
    error_label: str,
) -> dict[str, Any]:
    payload = None
    for attempt in range(2):
        raw_response = geogpt_adapter.complete(prompt)
        try:
            payload = _parse_json_payload(raw_response)
            break
        except (json.JSONDecodeError, TaxonRecognitionParseError) as error:
            if attempt == 1:
                raise ValueError(
                    f"GeoGPT {error_label} returned an unparseable response: {error}"
                ) from error
    assert payload is not None
    return payload


def _classify_formal_chunks(
    *,
    chunk_items: Sequence[Mapping[str, Any]],
    geogpt_adapter: GeoGPTCompleter,
) -> dict[int, str]:
    """Run Stage 1: classify chunks as formal or non-formal treatment areas."""

    classifications: dict[int, str] = {}
    batches = _batch_by_prompt(chunk_items, build_chunk_classification_prompt)
    for batch_no, batch in enumerate(batches, start=1):
        prompt = build_chunk_classification_prompt(batch)
        batch_classifications = None
        for attempt in range(2):
            raw_response = geogpt_adapter.complete(prompt)
            try:
                batch_classifications = parse_chunk_classification(
                    raw_response,
                    chunk_items=batch,
                )
                break
            except (json.JSONDecodeError, TaxonRecognitionParseError) as error:
                if attempt == 1:
                    raise ValueError(
                        f"GeoGPT classification batch {batch_no} returned an "
                        f"unparseable response: {error}"
                    ) from error
        assert batch_classifications is not None
        classifications.update(batch_classifications)
    return classifications


def _candidate_id(verbatim_name: str) -> str:
    return sha256(verbatim_name.encode("utf-8")).hexdigest()[:16]


def _normalise_classifications(
    classifications: Mapping[Any, str],
) -> dict[int, str]:
    normalised: dict[int, str] = {}
    for key, value in classifications.items():
        if isinstance(key, bool):
            continue
        if isinstance(key, int):
            chunk_seq = key
        elif isinstance(key, str) and key.isdigit():
            chunk_seq = int(key)
        else:
            continue
        normalised[chunk_seq] = value
    return normalised


def _extract_candidate_targets(
    *,
    formal_chunk_items: Sequence[Mapping[str, Any]],
    geogpt_adapter: GeoGPTCompleter,
) -> list[Any]:
    """Run Stage 2: extract high-recall formal-target candidates."""

    raw_candidates: list[Any] = []
    batches = _batch_by_prompt(formal_chunk_items, build_formal_taxon_prompt)
    for batch_no, batch in enumerate(batches, start=1):
        prompt = build_formal_taxon_prompt(batch)
        payload = _complete_payload(
            geogpt_adapter=geogpt_adapter,
            prompt=prompt,
            error_label=f"formal taxon candidate batch {batch_no}",
        )
        batch_candidates = payload.get("targets", [])
        if isinstance(batch_candidates, list):
            raw_candidates.extend(batch_candidates)
    return raw_candidates


def _build_target_review_items(
    raw_candidates: Sequence[Any],
    chunk_items: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Build Stage 3 review items from exact verbatim_name occurrences."""

    candidates: dict[str, dict[str, Any]] = {}
    for candidate in raw_candidates:
        if not isinstance(candidate, Mapping):
            continue
        verbatim_name = candidate.get("verbatim_name")
        if not isinstance(verbatim_name, str) or not verbatim_name.strip():
            continue
        if verbatim_name in candidates:
            continue

        scientific_name = candidate.get("scientific_name")
        taxon_level = candidate.get("taxon_level")
        candidates[verbatim_name] = {
            "candidate_id": _candidate_id(verbatim_name),
            "verbatim_name": verbatim_name,
            "scientific_name": scientific_name if isinstance(scientific_name, str) else "",
            "taxon_level": taxon_level if isinstance(taxon_level, str) else "",
            "occurrences": [],
        }

    review_items: list[dict[str, Any]] = []
    for candidate in candidates.values():
        occurrences: list[dict[str, Any]] = []
        seen_chunk_seqs: set[int] = set()
        for index, item in enumerate(chunk_items):
            if len(occurrences) >= _STAGE3_MAX_OCCURRENCES_PER_CANDIDATE:
                break

            text = item.get("text")
            if not isinstance(text, str) or candidate["verbatim_name"] not in text:
                continue

            chunk_seq = item.get("chunk_seq")
            if (
                not isinstance(chunk_seq, int)
                or isinstance(chunk_seq, bool)
                or chunk_seq in seen_chunk_seqs
            ):
                continue

            seen_chunk_seqs.add(chunk_seq)
            context_chunks: list[dict[str, Any]] = []
            for context_index in range(
                max(0, index - _STAGE3_PREVIOUS_CONTEXT_CHUNKS),
                min(len(chunk_items), index + _STAGE3_NEXT_CONTEXT_CHUNKS + 1),
            ):
                context_item = chunk_items[context_index]
                context_chunks.append(
                    {
                        "chunk_seq": context_item.get("chunk_seq"),
                        "block_type": context_item.get("block_type"),
                        "section": context_item.get("section"),
                        "text": context_item.get("text"),
                    }
                )

            occurrences.append(
                {
                    "occurrence_index": len(occurrences),
                    "focus_chunk_seq": chunk_seq,
                    "chunks": context_chunks,
                }
            )

        candidate["occurrences"] = occurrences
        while (
            len(candidate["occurrences"]) > 1
            and len(build_target_review_prompt([candidate])) > MAX_STAGE3_PROMPT_CHARS
        ):
            candidate["occurrences"].pop()

        if candidate["occurrences"]:
            review_items.append(candidate)

    return review_items


def _batch_target_review_items(
    review_items: Sequence[Mapping[str, Any]],
) -> list[list[Mapping[str, Any]]]:
    batches: list[list[Mapping[str, Any]]] = []
    current_batch: list[Mapping[str, Any]] = []
    for item in review_items:
        if not current_batch:
            current_batch = [item]
            continue

        candidate_batch = [*current_batch, item]
        if len(build_target_review_prompt(candidate_batch)) > MAX_STAGE3_PROMPT_CHARS:
            batches.append(current_batch)
            current_batch = [item]
        else:
            current_batch = candidate_batch

    if current_batch:
        batches.append(current_batch)
    return batches


def _review_candidate_targets(
    *,
    raw_candidates: Sequence[Any],
    chunk_items: Sequence[Mapping[str, Any]],
    geogpt_adapter: GeoGPTCompleter,
) -> tuple[dict[str, str], list[RecognitionWarning]]:
    """Run Stage 3: make the final target/non-target decision for candidates."""

    review_items = _build_target_review_items(
        raw_candidates=raw_candidates,
        chunk_items=chunk_items,
    )
    if not review_items:
        return {}, []

    verdicts: dict[str, str] = {}
    warnings: list[RecognitionWarning] = []
    batches = _batch_target_review_items(review_items)
    for batch_no, batch in enumerate(batches, start=1):
        prompt = build_target_review_prompt(batch)
        payload = _complete_payload(
            geogpt_adapter=geogpt_adapter,
            prompt=prompt,
            error_label=f"Stage 3 target review batch {batch_no}",
        )
        payload_json = json.dumps(payload, ensure_ascii=False)
        batch_verdicts, batch_warnings = parse_target_review(
            payload_json,
            review_items=batch,
        )
        verdicts.update(batch_verdicts)
        warnings.extend(batch_warnings)

    return verdicts, warnings


def recognize_taxa(
    *,
    document_id: str,
    source_path: str,
    chunk_items: Sequence[Mapping[str, Any]],
    geogpt_adapter: GeoGPTCompleter,
    classifications: Mapping[Any, str] | None = None,
) -> TaxonRecognition:
    """Run three-stage GeoGPT recognition on formal treatment chunks."""

    all_chunk_items = list(chunk_items)
    if classifications is None:
        stage1_classifications = _classify_formal_chunks(
            chunk_items=all_chunk_items,
            geogpt_adapter=geogpt_adapter,
        )
    else:
        stage1_classifications = _normalise_classifications(classifications)

    formal_chunk_items = [
        item
        for item in all_chunk_items
        if stage1_classifications.get(item["chunk_seq"]) == "formal_treatment"
    ]

    if not formal_chunk_items:
        return TaxonRecognition(
            document_id=document_id,
            targets=(),
            synonymy_and_history=(),
            warnings=(
                RecognitionWarning(
                    code="no_formal_treatment_chunks",
                    message=(
                        "Stage one found no formal taxonomic treatment chunks; "
                        f"inspect source file: {source_path}"
                    ),
                ),
            ),
        )

    raw_candidates = _extract_candidate_targets(
        formal_chunk_items=formal_chunk_items,
        geogpt_adapter=geogpt_adapter,
    )
    verdicts, review_warnings = _review_candidate_targets(
        raw_candidates=raw_candidates,
        chunk_items=all_chunk_items,
        geogpt_adapter=geogpt_adapter,
    )

    targets_after_review: list[Mapping[str, Any]] = []
    for candidate in raw_candidates:
        if not isinstance(candidate, Mapping):
            review_warnings.append(
                RecognitionWarning(
                    code="invalid_target",
                    message="target item is not an object",
                )
            )
            continue

        verbatim_name = candidate.get("verbatim_name")
        if not isinstance(verbatim_name, str) or not verbatim_name.strip():
            review_warnings.append(
                RecognitionWarning(
                    code="invalid_target",
                    message="target item is missing required string fields",
                )
            )
            continue

        candidate_id = _candidate_id(verbatim_name)
        verdict = verdicts.get(candidate_id)
        if verdict != "formal_target":
            review_warnings.append(
                RecognitionWarning(
                    code="stage3_rejected_not_target",
                    message=(
                        f"Stage 3 rejected candidate {candidate_id} "
                        f"{verbatim_name!r}: "
                        f"{verdict or 'missing review; treated as not target'}"
                    ),
                )
            )
            continue

        targets_after_review.append(candidate)

    merged_response = json.dumps(
        {
            "targets": targets_after_review,
            "synonymy_and_history": [],
        },
        ensure_ascii=False,
    )
    recognition = parse_taxon_recognition(
        merged_response,
        chunk_items=all_chunk_items,
        document_id=document_id,
        source_path=source_path,
    )
    return recognition.model_copy(
        update={
            "warnings": (
                *recognition.warnings,
                *review_warnings,
            ),
        }
    )
