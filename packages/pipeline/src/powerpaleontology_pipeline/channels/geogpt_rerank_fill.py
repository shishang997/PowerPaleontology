from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Protocol

from powerpaleontology_core import BBox, Chunk, ChunkPageSpan
from powerpaleontology_embedding_adapter import (
    EmbeddingConfig,
    OllamaEmbeddingAdapter,
)
from powerpaleontology_extraction import (
    DESCRIPTION_FIELDS,
    EvidencePack,
    TaxonExtraction,
    TaxonRecognition,
    build_taxon_scopes,
    locate_mentions,
)
from powerpaleontology_extraction.evidence_retrieval import (
    ChunkEvidenceUnit,
    ScopeEvidenceRetriever,
)
from powerpaleontology_extraction.field_fill import (
    FieldFillResult,
    normalise_geo_field_fill_result,
)
from powerpaleontology_extraction.rerank import (
    fallback_geo_rerank_result,
    normalise_geo_rerank_result,
)
from powerpaleontology_extraction.schema import EvidenceCitation
from powerpaleontology_extraction.validation import validate_taxon_extraction
from powerpaleontology_geogpt_adapter import (
    GeoGPTConfig,
    GeoGPTHTTPAdapter,
)

from ..bootstrap import ROOT, load_env
from ..errors import PipelineError
from ..reporting import write_report
from ..state import DEFAULT_DEBUG_DIR, DEFAULT_OUTPUT_DIR, write_json_atomic


GEOGPT_RERANK_PROMPT = r"""You are a paleontological evidence reranker.

INPUT
You receive one target scope, ordered candidate chunks, and top_k.

TASK
Rerank the candidate chunks by usefulness for extracting this target taxon.
Return up to top_k chunks. Preserve contextual usefulness, not lexical overlap alone.

OUTPUT RULES
- Return exactly one JSON object and no Markdown or explanation.
- Do not copy text or quotes.
- chunk_id must be chosen from allowed_chunk_ids.
- rank must be a one-based integer.
- confidence must be one of high, medium, low.

Return this exact shape:
{"scope_id":"string","reranked_chunks":[{"rank":1,"chunk_id":"string","confidence":"high|medium|low"}]}
"""


GEOGPT_FIELD_FILL_PROMPT = r"""You are a paleontological field filler.

INPUT
You receive one target taxon, one description field, and candidate evidence units.

TASK
Choose only evidence units that contain text belonging to the requested field.
If no candidate contains that field, return empty.

OUTPUT RULES
- Return exactly one JSON object and no Markdown or explanation.
- Do not copy values or quotes.
- value_refs stores chunk_id values only.
- evidence_unit_ids stores allowed unit_id values only.
- confidence must be one of high, medium, low.
- Preserve the best contextual evidence order in evidence_unit_ids.

Return this exact shape:
{"field_path":"string","status":"filled|empty","value_refs":[{"chunk_id":"string"}],"evidence_unit_ids":["string"],"confidence":"high|medium|low"}
"""


class GeoGPTStringAdapter(Protocol):
    def complete(self, prompt: str) -> str: ...

    def close(self) -> None: ...


def _stage_paths(debug_dir: Path) -> dict[str, Path]:
    return {
        "locate_mentions": debug_dir / "05_locate_mentions.json",
        "build_scopes": debug_dir / "06_build_scopes.json",
        "retrieve_evidence": debug_dir / "07_retrieve_evidence.json",
        "geogpt_rerank": debug_dir / "08_geogpt_rerank.json",
        "field_fills": debug_dir / "09_field_fills.json",
    }


def _extract_json_text(raw_response: str) -> str:
    text = raw_response.strip()
    fence = re.match(
        r"^```(?:json)?\s*(?P<json>.*)\s*```$",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if fence:
        text = fence.group("json").strip()
    first_brace = text.find("{")
    last_brace = text.rfind("}")
    if first_brace < 0 or last_brace <= first_brace:
        raise ValueError("GeoGPT response contains no JSON object")
    return text[first_brace:last_brace + 1]


def _parse_geo_json(raw_response: str) -> Any:
    try:
        return json.loads(_extract_json_text(raw_response), strict=False)
    except (json.JSONDecodeError, ValueError) as error:
        raise ValueError("GeoGPT returned invalid JSON") from error


def _bbox_payload_to_bbox(payload: Any) -> BBox | None:
    if not isinstance(payload, dict):
        return None
    values = [payload.get(key) for key in ("x0", "x1", "y0", "y1")]
    if not all(isinstance(value, int | float) for value in values):
        return None
    return BBox(*(float(value) for value in values))


def _page_spans_payload_to_page_spans(
    payload: Any,
) -> list[ChunkPageSpan]:
    if not isinstance(payload, list):
        return []
    page_spans: list[ChunkPageSpan] = []
    for page_span in payload:
        if not isinstance(page_span, dict):
            continue
        page_no = page_span.get("page_no")
        if not isinstance(page_no, int) or isinstance(page_no, bool):
            continue
        page_spans.append(
            ChunkPageSpan(
                page_no=page_no,
                bbox=_bbox_payload_to_bbox(page_span.get("bbox")),
            )
        )
    return page_spans


def _load_chunks_json(path: Path) -> tuple[list[Chunk], list[dict[str, Any]]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"chunks JSON must be an object: {path}")

    raw_chunk_items = payload.get("chunk_items")
    raw_chunks = payload.get("chunks")
    if raw_chunk_items is None and isinstance(raw_chunks, list):
        raw_chunk_items = raw_chunks
    if not isinstance(raw_chunk_items, list) or not raw_chunk_items:
        raise ValueError(f"chunks JSON has no chunk_items: {path}")

    old_chunks_by_seq = {
        item.get("chunk_seq"): item
        for item in raw_chunks
        if isinstance(item, dict) and isinstance(item.get("chunk_seq"), int)
    } if isinstance(raw_chunks, list) else {}

    chunks: list[Chunk] = []
    chunk_items: list[dict[str, Any]] = []
    for raw_item in raw_chunk_items:
        if not isinstance(raw_item, dict):
            raise ValueError(f"chunks JSON contains an invalid chunk item: {path}")
        item = dict(raw_item)
        old_item = old_chunks_by_seq.get(item.get("chunk_seq"), {})
        for field in ("document_id", "block_ids", "section"):
            if field not in item and field in old_item:
                item[field] = old_item[field]

        chunk_id = item.get("chunk_id")
        document_id = item.get("document_id")
        chunk_seq = item.get("chunk_seq")
        page_no = item.get("page_no")
        block_ids = item.get("block_ids")
        block_type = item.get("block_type")
        text = item.get("text")
        if not isinstance(chunk_id, str) or not chunk_id:
            raise ValueError(f"chunks JSON contains an invalid chunk_id: {path}")
        if not isinstance(document_id, str) or not document_id:
            raise ValueError(f"chunks JSON contains an invalid document_id: {path}")
        if not isinstance(chunk_seq, int) or isinstance(chunk_seq, bool):
            raise ValueError(f"chunks JSON contains an invalid chunk_seq: {path}")
        if not isinstance(page_no, int) or isinstance(page_no, bool):
            raise ValueError(f"chunks JSON contains an invalid page_no: {path}")
        if not isinstance(block_ids, list) or not all(
            isinstance(block_id, str) for block_id in block_ids
        ):
            raise ValueError(f"chunks JSON contains invalid block_ids: {path}")
        if not isinstance(block_type, str) or not block_type:
            raise ValueError(f"chunks JSON contains an invalid block_type: {path}")
        if not isinstance(text, str):
            raise ValueError(f"chunks JSON contains an invalid text: {path}")

        chunk_item = {
            "chunk_id": chunk_id,
            "document_id": document_id,
            "chunk_seq": chunk_seq,
            "page_no": page_no,
            "block_ids": block_ids,
            "block_type": block_type,
            "section": item.get("section"),
            "text": text,
            "bbox": item.get("bbox"),
            "page_spans": item.get("page_spans", []),
        }
        chunks.append(
            Chunk(
                chunk_id=chunk_id,
                document_id=document_id,
                page_no=page_no,
                block_ids=block_ids,
                text=text,
                section=item.get("section"),
                bbox=_bbox_payload_to_bbox(item.get("bbox")),
                page_spans=_page_spans_payload_to_page_spans(
                    item.get("page_spans")
                ),
            )
        )
        chunk_items.append(chunk_item)
    return chunks, chunk_items


def _load_recognition(path: Path) -> TaxonRecognition:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"recognition JSON must be an object: {path}")
    return TaxonRecognition.model_validate(payload)


def _load_document_metadata(path: Path) -> tuple[str, str | None]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"document JSON must be an object: {path}")
    source_path = payload.get("source_path")
    if not isinstance(source_path, str):
        raise ValueError(f"document JSON has no source_path: {path}")
    title = payload.get("title")
    if title is not None and not isinstance(title, str):
        raise ValueError(f"document JSON has invalid title: {path}")
    return source_path, title


def _rerank_scope(
    *,
    geogpt_adapter: GeoGPTStringAdapter,
    scope: Any,
    evidence_pack: EvidencePack,
    chunks_by_id: dict[str, Chunk],
    top_k: int,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    from powerpaleontology_extraction.rerank import allowed_rerank_chunk_ids

    allowed_chunk_ids = allowed_rerank_chunk_ids(
        scope=scope,
        evidence_pack=evidence_pack,
    )
    if not allowed_chunk_ids:
        result = fallback_geo_rerank_result(scope)
        return result.model_dump(mode="json"), []

    prompt = json.dumps(
        {
            "prompt": GEOGPT_RERANK_PROMPT,
            "scope": scope.model_dump(mode="json"),
            "allowed_chunk_ids": list(allowed_chunk_ids),
            "chunks": [
                {
                    "chunk_id": chunk_id,
                    "text": chunks_by_id[chunk_id].text,
                }
                for chunk_id in allowed_chunk_ids
            ],
            "top_k": top_k,
        },
        ensure_ascii=False,
    )
    warnings: list[dict[str, Any]] = []
    try:
        raw_result = _parse_geo_json(geogpt_adapter.complete(prompt))
        result, rerank_warnings = normalise_geo_rerank_result(
            raw_result,
            scope=scope,
            top_k=top_k,
        )
        warnings.extend(
            warning.model_dump(mode="json") for warning in rerank_warnings
        )
    except Exception as error:
        result = fallback_geo_rerank_result(scope)
        warnings.append(
            {
                "code": "geogpt_rerank_invalid",
                "message": str(error),
            }
        )
    return result.model_dump(mode="json"), warnings


def _field_candidates(
    *,
    evidence_pack: EvidencePack,
    field_name: str,
    field_top_k: int,
) -> list[Any]:
    direct = [
        unit
        for unit in evidence_pack.direct_evidence
        if unit.matched_field == field_name
    ]
    if direct:
        return direct[:field_top_k]

    contextual = [
        unit
        for unit in evidence_pack.scope_context
        if unit.matched_field in (None, field_name)
    ]
    return contextual[:field_top_k]


def _fill_field(
    *,
    geogpt_adapter: GeoGPTStringAdapter,
    scope: Any,
    evidence_pack: EvidencePack,
    field_name: str,
    field_top_k: int,
) -> tuple[FieldFillResult, dict[str, Any] | None, list[str]]:
    candidates = _field_candidates(
        evidence_pack=evidence_pack,
        field_name=field_name,
        field_top_k=field_top_k,
    )
    if not candidates:
        return (
            FieldFillResult(
                field_path=f"record.descriptions.{field_name}",
                status="empty",
                confidence="low",
            ),
            None,
            [],
        )

    prompt = json.dumps(
        {
            "prompt": GEOGPT_FIELD_FILL_PROMPT,
            "target_scientific_name": scope.target_scientific_name,
            "field_path": f"record.descriptions.{field_name}",
            "candidates": [
                {
                    "unit_id": unit.unit_id,
                    "chunk_id": unit.chunk_id,
                    "role": unit.role,
                    "text": unit.text,
                }
                for unit in candidates
            ],
        },
        ensure_ascii=False,
    )
    try:
        raw_result = _parse_geo_json(geogpt_adapter.complete(prompt))
        geo_result, errors = normalise_geo_field_fill_result(
            raw_result,
            field_path=f"record.descriptions.{field_name}",
            evidence_pack=evidence_pack,
        )
        if geo_result is None:
            raise ValueError("; ".join(errors) or "invalid GeoGPT field response")
        if geo_result.status == "filled" and not geo_result.evidence_unit_ids:
            raise ValueError("filled field has no evidence_unit_ids")
    except Exception as error:
        return (
            FieldFillResult(
                field_path=f"record.descriptions.{field_name}",
                status="empty",
                confidence="low",
            ),
            {
                "document_id": scope.document_id,
                "scope_id": scope.scope_id,
                "target_scientific_name": scope.target_scientific_name,
                "field_path": f"record.descriptions.{field_name}",
                "errors": [str(error)],
            },
            [],
        )

    units_by_id = {
        unit.unit_id: unit
        for units in (
            evidence_pack.direct_evidence,
            evidence_pack.scope_context,
            evidence_pack.comparison_evidence,
        )
        for unit in units
    }
    selected_units = [
        units_by_id[unit_id]
        for unit_id in geo_result.evidence_unit_ids
        if unit_id in units_by_id
    ]
    selected_units.sort(key=lambda unit: (unit.chunk_seq, unit.unit_id))
    citations = tuple(
        EvidenceCitation(
            chunk_id=unit.chunk_id,
            unit_id=unit.unit_id,
            quote=unit.text,
        )
        for unit in selected_units
    )
    value = [unit.text for unit in selected_units] or None
    return (
        FieldFillResult(
            field_path=geo_result.field_path,
            status=geo_result.status,
            value=value,
            citations=citations,
            confidence=geo_result.confidence,
        ),
        None,
        [],
    )


def _build_extraction(
    *,
    scope: Any,
    recognition: TaxonRecognition,
    evidence_pack: EvidencePack,
    chunks_by_id: dict[str, Chunk],
    field_results: list[FieldFillResult],
) -> TaxonExtraction:
    target = next(
        item
        for item in recognition.targets
        if item.scientific_name == scope.target_scientific_name
    )
    record_payload: dict[str, Any] = {
        "scientific_name": scope.target_scientific_name,
        "taxon_level": target.taxon_level,
        "descriptions": {},
    }
    evidence_payload: dict[str, Any] = {
    }
    target_chunk = next(
        chunk
        for chunk in chunks_by_id.values()
        if chunk.chunk_id == scope.target_chunk_id
    )
    target_unit = ChunkEvidenceUnit(
        unit_id=f"unit-{scope.scope_id}-target",
        document_id=scope.document_id,
        scope_id=scope.scope_id,
        target_scientific_name=scope.target_scientific_name,
        chunk_id=target_chunk.chunk_id,
        chunk_seq=scope.chunk_seq_start,
        block_type="heading",
        section=target_chunk.section,
        page_no=target_chunk.page_no,
        bbox=target_chunk.bbox,
        page_spans=list(target_chunk.page_spans),
        text=target_chunk.text,
        char_start=0,
        char_end=len(target_chunk.text),
        role="direct",
    )
    target_citation = EvidenceCitation(
        chunk_id=scope.target_chunk_id,
        unit_id=target_unit.unit_id,
        quote=scope.target_verbatim_name,
    ).model_dump(mode="json")
    evidence_payload["record.scientific_name"] = [target_citation]
    evidence_payload["record.taxon_level"] = [target_citation]
    for field_result in field_results:
        if field_result.status != "filled" or field_result.value is None:
            continue
        record_payload["descriptions"][
            field_result.field_path.rsplit(".", 1)[1]
        ] = field_result.value
        evidence_payload[field_result.field_path] = [
            citation.model_dump(mode="json")
            for citation in field_result.citations
        ]
    extraction = TaxonExtraction.model_validate(
        {
            "record": record_payload,
            "evidence": evidence_payload,
        }
    )
    evidence_units = [
        unit
        for unit in (
            target_unit,
            *evidence_pack.direct_evidence,
            *evidence_pack.scope_context,
            *evidence_pack.comparison_evidence,
        )
    ]
    return validate_taxon_extraction(
        extraction,
        evidence_units=evidence_units,
        target_taxon=scope.target_scientific_name,
    )


def run_geogpt_rerank_fill(
    *,
    debug: bool,
    debug_dir: Path = DEFAULT_DEBUG_DIR,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    top_k: int = 5,
    field_top_k: int = 6,
    geogpt_adapter: GeoGPTStringAdapter | None = None,
) -> dict[str, Any]:
    """Run mention, scope, retrieval, GeoGPT rerank and field-fill stages."""

    load_env(ROOT / ".env")
    stage_paths = _stage_paths(debug_dir)

    def save_stage(stage: str, payload: Any) -> None:
        if debug:
            write_json_atomic(stage_paths[stage], payload)

    def run_stage(stage: str, function):
        try:
            return function()
        except Exception as error:
            raise PipelineError(stage, error) from error

    chunks, chunk_items = run_stage(
        "load_chunks",
        lambda: _load_chunks_json(debug_dir / "03_build_chunks.json"),
    )
    block_types = {
        item["chunk_id"]: item["block_type"]
        for item in chunk_items
    }
    recognition = run_stage(
        "load_recognition",
        lambda: _load_recognition(debug_dir / "04_recognize_taxa.json"),
    )
    document_source_path, document_title = run_stage(
        "load_document_metadata",
        lambda: _load_document_metadata(debug_dir / "01_parse_document.json"),
    )

    location = run_stage(
        "locate_mentions",
        lambda: locate_mentions(
            recognition=recognition,
            chunks=chunks,
            block_types=block_types,
        ),
    )
    save_stage("locate_mentions", location.to_dict())

    scopes = run_stage(
        "build_scopes",
        lambda: build_taxon_scopes(
            location=location,
            chunk_items=chunk_items,
        ),
    )
    save_stage("build_scopes", scopes.to_dict())

    embedding_adapter = OllamaEmbeddingAdapter(
        config=EmbeddingConfig.from_env(),
    )
    retriever = ScopeEvidenceRetriever(embedding_adapter=embedding_adapter)
    try:
        evidence_packs = run_stage(
            "retrieve_evidence",
            lambda: [
                retriever.build_evidence_pack(
                    scope=scope,
                    location=location,
                    chunk_items=chunk_items,
                    recognition=recognition,
                )
                for scope in scopes.scopes
            ],
        )
    finally:
        embedding_adapter.close()
    save_stage(
        "retrieve_evidence",
        {
            "evidence_packs": [
                pack.to_dict() for pack in evidence_packs
            ],
        },
    )

    chunks_by_id = {chunk.chunk_id: chunk for chunk in chunks}
    adapter_context = (
        None if geogpt_adapter is not None
        else GeoGPTHTTPAdapter(config=GeoGPTConfig.from_env())
    )
    active_adapter = geogpt_adapter or adapter_context
    rerank_results: list[dict[str, Any]] = []
    rerank_warnings: list[dict[str, Any]] = []
    extraction_results: list[dict[str, Any]] = []
    extraction_failures: list[dict[str, Any]] = []
    field_fill_results: list[dict[str, Any]] = []
    try:
        for scope, evidence_pack in zip(
            scopes.scopes,
            evidence_packs,
            strict=True,
        ):
            rerank, warnings = run_stage(
                "geogpt_rerank",
                lambda scope=scope, evidence_pack=evidence_pack: _rerank_scope(
                    geogpt_adapter=active_adapter,
                    scope=scope,
                    evidence_pack=evidence_pack,
                    chunks_by_id=chunks_by_id,
                    top_k=top_k,
                ),
            )
            rerank_results.append(rerank)
            rerank_warnings.extend(
                {
                    "document_id": scope.document_id,
                    "scope_id": scope.scope_id,
                    **warning,
                }
                for warning in warnings
            )

            field_results: list[FieldFillResult] = []
            for field_name in DESCRIPTION_FIELDS:
                field_result, failure, errors = run_stage(
                    "field_fill",
                    lambda scope=scope, evidence_pack=evidence_pack, field_name=field_name: _fill_field(
                        geogpt_adapter=active_adapter,
                        scope=scope,
                        evidence_pack=evidence_pack,
                        field_name=field_name,
                        field_top_k=field_top_k,
                    ),
                )
                field_results.append(field_result)
                if failure:
                    extraction_failures.append(failure)
                errors.extend([])
            field_fill_results.extend(
                field_result.model_dump(mode="json")
                for field_result in field_results
            )

            try:
                extraction = _build_extraction(
                    scope=scope,
                    recognition=recognition,
                    evidence_pack=evidence_pack,
                    chunks_by_id=chunks_by_id,
                    field_results=field_results,
                )
                extraction_results.append(extraction.model_dump(mode="json"))
            except Exception as error:
                extraction_failures.append(
                    {
                        "document_id": scope.document_id,
                        "scope_id": scope.scope_id,
                        "target_scientific_name": scope.target_scientific_name,
                        "field_path": "record",
                        "errors": [str(error)],
                    }
                )
    finally:
        if adapter_context is not None:
            adapter_context.close()

    save_stage(
        "geogpt_rerank",
        {
            "reranks": rerank_results,
            "warnings": rerank_warnings,
        },
    )
    save_stage(
        "field_fills",
        {
            "field_fills": field_fill_results,
            "failures": extraction_failures,
        },
    )

    report_path = output_dir / (
        f"{Path(document_source_path).name}.full_extraction.json"
    )
    return write_report(
        source_path=Path(document_source_path),
        document_id=recognition.document_id,
        title=document_title,
        recognition=recognition,
        location=location,
        scopes=scopes,
        evidence_packs=evidence_packs,
        extraction_results=extraction_results,
        extraction_failures=extraction_failures,
        report_path=report_path,
    )


def run_geogpt_rerank_fill_from_stage07(
    *,
    debug: bool,
    debug_dir: Path = DEFAULT_DEBUG_DIR,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    top_k: int = 5,
    field_top_k: int = 6,
    geogpt_adapter: GeoGPTStringAdapter | None = None,
) -> dict[str, Any]:
    """Resume GeoGPT rerank/fill from persisted stage 05-07 outputs."""

    load_env(ROOT / ".env")
    stage_paths = _stage_paths(debug_dir)

    def save_stage(stage: str, payload: Any) -> None:
        if debug:
            write_json_atomic(stage_paths[stage], payload)

    def run_stage(stage: str, function):
        try:
            return function()
        except Exception as error:
            raise PipelineError(stage, error) from error

    def load_json(path: Path) -> Any:
        return json.loads(path.read_text(encoding="utf-8"))

    chunks, chunk_items = run_stage(
        "load_chunks",
        lambda: _load_chunks_json(debug_dir / "03_build_chunks.json"),
    )
    block_types = {
        item["chunk_id"]: item["block_type"]
        for item in chunk_items
    }
    recognition = run_stage(
        "load_recognition",
        lambda: _load_recognition(debug_dir / "04_recognize_taxa.json"),
    )
    document_source_path, document_title = run_stage(
        "load_document_metadata",
        lambda: _load_document_metadata(debug_dir / "01_parse_document.json"),
    )
    location = run_stage(
        "load_location",
        lambda: locate_mentions(
            recognition=recognition,
            chunks=chunks,
            block_types=block_types,
        ).model_validate(load_json(stage_paths["locate_mentions"])),
    )
    scopes = run_stage(
        "load_scopes",
        lambda: build_taxon_scopes(
            location=location,
            chunk_items=chunk_items,
        ).model_validate(load_json(stage_paths["build_scopes"])),
    )
    evidence_payload = load_json(stage_paths["retrieve_evidence"])
    evidence_packs = run_stage(
        "load_evidence_packs",
        lambda: [
            EvidencePack.model_validate(pack)
            for pack in evidence_payload["evidence_packs"]
        ],
    )

    chunks_by_id = {chunk.chunk_id: chunk for chunk in chunks}
    adapter_context = (
        None if geogpt_adapter is not None
        else GeoGPTHTTPAdapter(config=GeoGPTConfig.from_env())
    )
    active_adapter = geogpt_adapter or adapter_context
    rerank_results: list[dict[str, Any]] = []
    rerank_warnings: list[dict[str, Any]] = []
    extraction_results: list[dict[str, Any]] = []
    extraction_failures: list[dict[str, Any]] = []
    field_fill_results: list[dict[str, Any]] = []
    try:
        for scope, evidence_pack in zip(
            scopes.scopes,
            evidence_packs,
            strict=True,
        ):
            rerank, warnings = run_stage(
                "geogpt_rerank",
                lambda scope=scope, evidence_pack=evidence_pack: _rerank_scope(
                    geogpt_adapter=active_adapter,
                    scope=scope,
                    evidence_pack=evidence_pack,
                    chunks_by_id=chunks_by_id,
                    top_k=top_k,
                ),
            )
            rerank_results.append(rerank)
            rerank_warnings.extend(
                {
                    "document_id": scope.document_id,
                    "scope_id": scope.scope_id,
                    **warning,
                }
                for warning in warnings
            )

            field_results: list[FieldFillResult] = []
            for field_name in DESCRIPTION_FIELDS:
                field_result, failure, errors = run_stage(
                    "field_fill",
                    lambda scope=scope, evidence_pack=evidence_pack, field_name=field_name: _fill_field(
                        geogpt_adapter=active_adapter,
                        scope=scope,
                        evidence_pack=evidence_pack,
                        field_name=field_name,
                        field_top_k=field_top_k,
                    ),
                )
                field_results.append(field_result)
                if failure:
                    extraction_failures.append(failure)
                errors.extend([])
            field_fill_results.extend(
                field_result.model_dump(mode="json")
                for field_result in field_results
            )

            try:
                extraction = _build_extraction(
                    scope=scope,
                    recognition=recognition,
                    evidence_pack=evidence_pack,
                    chunks_by_id=chunks_by_id,
                    field_results=field_results,
                )
                extraction_results.append(extraction.model_dump(mode="json"))
            except Exception as error:
                extraction_failures.append(
                    {
                        "document_id": scope.document_id,
                        "scope_id": scope.scope_id,
                        "target_scientific_name": scope.target_scientific_name,
                        "field_path": "record",
                        "errors": [str(error)],
                    }
                )
    finally:
        if adapter_context is not None:
            adapter_context.close()

    save_stage("geogpt_rerank", {"reranks": rerank_results, "warnings": rerank_warnings})
    save_stage(
        "field_fills",
        {
            "field_fills": field_fill_results,
            "failures": extraction_failures,
        },
    )

    report_path = output_dir / (
        f"{Path(document_source_path).name}.full_extraction.json"
    )
    return write_report(
        source_path=Path(document_source_path),
        document_id=recognition.document_id,
        title=document_title,
        recognition=recognition,
        location=location,
        scopes=scopes,
        evidence_packs=evidence_packs,
        extraction_results=extraction_results,
        extraction_failures=extraction_failures,
        report_path=report_path,
    )
