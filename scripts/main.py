from __future__ import annotations

import argparse
import json
from typing import Any

from .common import (
    DEFAULT_DEBUG_DIR,
    DEFAULT_OUTPUT_DIR,
    PipelineError,
    chunk_payload,
    document_payload,
    ensure_package_paths,
    load_env,
    resolve_input_path,
    ROOT,
    write_json_atomic,
)

ensure_package_paths()

from .build_chunks import build_chunks
from .build_scopes import build_scopes
from .extract_taxa import extract_taxa
from .locate_mentions import locate
from .parse_document import parse_document
from .recognize_taxa import recognize_taxa
from .retrieve_evidence import retrieve_evidence
from .select_body_region import select_region
from .write_report import write_report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the PowerPaleontology PDF extraction pipeline.",
    )
    parser.add_argument("--pdf", required=True, help="Input PDF path.")
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Write intermediate JSON files under data/output/debug/.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Stop after evidence retrieval without calling Gemini.",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    load_env(ROOT / ".env")

    pdf_path = resolve_input_path(args.pdf)
    debug_dir = DEFAULT_DEBUG_DIR
    output_dir = DEFAULT_OUTPUT_DIR
    stage_paths = {
        "parse_document": debug_dir / "01_parse_document.json",
        "select_body_region": debug_dir / "02_select_body_region.json",
        "build_chunks": debug_dir / "03_build_chunks.json",
        "recognize_taxa": debug_dir / "04_recognize_taxa.json",
        "locate_mentions": debug_dir / "05_locate_mentions.json",
        "build_scopes": debug_dir / "06_build_scopes.json",
        "retrieve_evidence": debug_dir / "07_retrieve_evidence.json",
        "extract_taxa": debug_dir / "08_extract_taxa.json",
    }

    def save_stage(stage: str, payload: Any) -> None:
        if args.debug:
            write_json_atomic(stage_paths[stage], payload)

    document = _run_stage(
        "parse_document",
        lambda: parse_document(pdf_path),
    )
    document_data = document_payload(document)
    save_stage("parse_document", document_data)

    region = _run_stage(
        "select_body_region",
        lambda: select_region(document),
    )
    save_stage("select_body_region", region.to_dict())

    chunks, chunk_items = _run_stage(
        "build_chunks",
        lambda: build_chunks(document, region),
    )
    save_stage(
        "build_chunks",
        {
            "chunks": [
                chunk_payload(chunk, chunk_seq)
                for chunk_seq, chunk in enumerate(chunks)
            ],
            "chunk_items": chunk_items,
        },
    )

    from powerpaleontology_embedding_adapter import (
        EmbeddingConfig,
        OllamaEmbeddingAdapter,
    )
    from powerpaleontology_geogpt_adapter import (
        GeoGPTConfig,
        GeoGPTHTTPAdapter,
    )

    embedding_adapter = OllamaEmbeddingAdapter(
        config=EmbeddingConfig.from_env(),
    )
    try:
        with GeoGPTHTTPAdapter(config=GeoGPTConfig.from_env()) as geogpt_adapter:
            recognition = _run_stage(
                "recognize_taxa",
                lambda: recognize_taxa(
                    document_id=document.document_id,
                    source_path=document.source_path,
                    chunk_items=chunk_items,
                    geogpt_adapter=geogpt_adapter,
                ),
            )
        save_stage("recognize_taxa", recognition.to_dict())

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

    if args.dry_run:
        summary = {
            "status": "dry_run_success",
            "pdf_path": str(pdf_path),
            "document_id": document.document_id,
            "scientific_names": len(scopes.scopes),
            "evidence_packs": len(evidence_packs),
        }
        print(json.dumps(summary, ensure_ascii=False))
        return 0

    from powerpaleontology_gemini_adapter import (
        GeminiConfig,
        GeminiHTTPAdapter,
    )

    with GeminiHTTPAdapter(config=GeminiConfig.from_env()) as gemini_adapter:
        extraction_results, extraction_failures = _run_stage(
            "extract_taxa",
            lambda: extract_taxa(
                evidence_packs=evidence_packs,
                gemini_adapter=gemini_adapter,
            ),
        )
    save_stage(
        "extract_taxa",
        {
            "extractions": extraction_results,
            "failures": extraction_failures,
        },
    )

    report_path = output_dir / f"{pdf_path.name}.full_extraction.json"
    report = write_report(
        pdf_path=pdf_path,
        document_id=document.document_id,
        title=document.title,
        recognition=recognition,
        location=location,
        scopes=scopes,
        evidence_packs=evidence_packs,
        extraction_results=extraction_results,
        extraction_failures=extraction_failures,
        report_path=report_path,
    )
    print(json.dumps(report, ensure_ascii=False))
    return 0


def _run_stage(stage: str, function) -> Any:
    try:
        return function()
    except Exception as error:
        raise PipelineError(stage, error) from error


if __name__ == "__main__":
    raise SystemExit(main())
