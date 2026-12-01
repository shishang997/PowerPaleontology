from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any
from typing import Protocol

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.common import (  # noqa: E402
    DEFAULT_DEBUG_DIR,
    DEFAULT_OUTPUT_DIR,
    ensure_package_paths,
    PipelineError,
    load_env,
    write_json_atomic,
)

ensure_package_paths()

from powerpaleontology_core import BBox, Chunk, ChunkPageSpan  # noqa: E402
from powerpaleontology_extraction import (  # noqa: E402
    TaxonRecognition,
    extract_taxon_recognition_json_text,
)
from powerpaleontology_embedding_adapter import (  # noqa: E402
    EmbeddingConfig,
    OllamaEmbeddingAdapter,
)
from powerpaleontology_geogpt_adapter import (  # noqa: E402
    GeoGPTConfig,
    GeoGPTHTTPAdapter,
)

from scripts.build_scopes import build_scopes  # noqa: E402
from scripts.extract_taxa import extract_taxa  # noqa: E402
from scripts.locate_mentions import locate  # noqa: E402
from scripts.retrieve_evidence import retrieve_evidence  # noqa: E402
from scripts.write_report import write_report  # noqa: E402


def _stage_paths(debug_dir: Path) -> dict[str, Path]:
    return {
        "parse_document": debug_dir / "01_parse_document.json",
        "build_chunks": debug_dir / "03_build_chunks.json",
        "recognize_taxa": debug_dir / "04_recognize_taxa_llm_swap.json",
        "locate_mentions": debug_dir / "05_locate_mentions_llm_swap.json",
        "build_scopes": debug_dir / "06_build_scopes_llm_swap.json",
        "retrieve_evidence": debug_dir / "07_retrieve_evidence_llm_swap.json",
        "extract_taxa": debug_dir / "08_extract_taxa_llm_swap.json",
    }


class GeoGPTJSONCompleter(Protocol):
    def complete(self, prompt: str) -> dict[str, Any]: ...


class GeoGPTJSONAdapter:
    """Adapt GeoGPT string output to the existing Gemini JSON extraction interface."""

    def __init__(self, adapter: GeoGPTHTTPAdapter) -> None:
        self.adapter = adapter

    def close(self) -> None:
        self.adapter.close()

    def complete(self, prompt: str) -> dict[str, Any]:
        raw_response = self.adapter.complete(prompt)
        json_text = extract_taxon_recognition_json_text(raw_response)
        payload = json.loads(json_text, strict=False)
        if not isinstance(payload, dict):
            raise ValueError("GeoGPT extraction response is not a JSON object")
        return payload


def _bbox_payload_to_bbox(payload: Any) -> BBox | None:
    if payload is None:
        return None
    return BBox(
        x0=payload["x0"],
        x1=payload["x1"],
        y0=payload["y0"],
        y1=payload["y1"],
    )


def _load_chunks_json(path: Path) -> tuple[list[Chunk], list[dict[str, Any]]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"chunks JSON must be an object: {path}")

    raw_chunks = payload.get("chunks")
    raw_chunk_items = payload.get("chunk_items")
    if not isinstance(raw_chunks, list):
        raise ValueError(f"chunks JSON has no chunks: {path}")
    if not isinstance(raw_chunk_items, list) or not raw_chunk_items:
        raise ValueError(f"chunks JSON has no chunk_items: {path}")

    chunks: list[Chunk] = []
    for item in raw_chunks:
        page_spans: list[ChunkPageSpan] = []
        raw_page_spans = item.get("page_spans", [])
        if isinstance(raw_page_spans, list):
            for page_span in raw_page_spans:
                page_spans.append(
                    ChunkPageSpan(
                        page_no=page_span["page_no"],
                        bbox=_bbox_payload_to_bbox(page_span.get("bbox")),
                    )
                )
        chunks.append(
            Chunk(
                chunk_id=item["chunk_id"],
                document_id=item["document_id"],
                page_no=item["page_no"],
                block_ids=item["block_ids"],
                text=item["text"],
                section=item.get("section"),
                bbox=_bbox_payload_to_bbox(item.get("bbox")),
                page_spans=page_spans,
            )
        )
    return chunks, raw_chunk_items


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


def run_geogpt_stage(
    *,
    debug: bool,
    debug_dir: Path = DEFAULT_DEBUG_DIR,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
) -> dict[str, Any]:
    load_env(ROOT / ".env")
    stage_paths = _stage_paths(debug_dir)

    def save_stage(stage: str, payload: Any) -> None:
        if debug:
            write_json_atomic(stage_paths[stage], payload)

    chunks, chunk_items = _load_chunks_json(stage_paths["build_chunks"])
    recognition = _load_recognition(stage_paths["recognize_taxa"])
    document_source_path, document_title = _load_document_metadata(
        stage_paths["parse_document"],
    )

    location = _run_stage(
        "locate_mentions",
        lambda: locate(recognition=recognition, chunks=chunks),
    )
    save_stage("locate_mentions", location.to_dict())

    scopes = _run_stage(
        "build_scopes",
        lambda: build_scopes(
            location=location,
            chunk_items=chunk_items,
        ),
    )
    save_stage("build_scopes", scopes.to_dict())

    embedding_adapter = OllamaEmbeddingAdapter(
        config=EmbeddingConfig.from_env(),
    )
    try:
        evidence_packs = _run_stage(
            "retrieve_evidence",
            lambda: retrieve_evidence(
                scopes=scopes,
                location=location,
                chunk_items=chunk_items,
                recognition=recognition,
                embedding_adapter=embedding_adapter,
            ),
        )
        save_stage(
            "retrieve_evidence",
            {
                "evidence_packs": [
                    pack.to_dict() for pack in evidence_packs
                ],
            },
        )
    finally:
        embedding_adapter.close()

    with GeoGPTHTTPAdapter(config=GeoGPTConfig.from_env()) as geogpt_adapter:
        extraction_results, extraction_failures = _run_stage(
            "extract_taxa",
            lambda: extract_taxa(
                evidence_packs=evidence_packs,
                gemini_adapter=GeoGPTJSONAdapter(geogpt_adapter),
            ),
        )
    save_stage(
        "extract_taxa",
        {
            "extractions": extraction_results,
            "failures": extraction_failures,
        },
    )

    report_path = output_dir / (
        f"{Path(document_source_path).name}.llm_swap.full_extraction.json"
    )
    report = write_report(
        pdf_path=Path(document_source_path),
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
    return report


def _run_stage(stage: str, function) -> Any:
    try:
        return function()
    except Exception as error:
        raise PipelineError(stage, error) from error


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the GeoGPT extraction stage of the swapped pipeline.",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Write extraction-stage intermediates under data/output/debug/.",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    report = run_geogpt_stage(
        debug=args.debug,
    )
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
