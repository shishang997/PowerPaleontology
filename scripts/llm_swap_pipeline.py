from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Protocol

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.common import (  # noqa: E402
    DEFAULT_DEBUG_DIR,
    DEFAULT_OUTPUT_DIR,
    PipelineError,
    chunk_payload,
    document_payload,
    ensure_package_paths,
    load_env,
    write_json_atomic,
)

ensure_package_paths()

from powerpaleontology_extraction import (  # noqa: E402
    TaxonRecognition,
    extract_taxon_recognition_json_text,
    parse_taxon_recognition,
)
from powerpaleontology_gemini_adapter import (  # noqa: E402
    GeminiConfig,
    GeminiFilesHTTPAdapter,
)
from powerpaleontology_geogpt_adapter import (  # noqa: E402
    GeoGPTConfig,
    GeoGPTHTTPAdapter,
)

from .build_chunks import build_chunks  # noqa: E402
from .build_scopes import build_scopes  # noqa: E402
from .extract_taxa import extract_taxa  # noqa: E402
from .locate_mentions import locate  # noqa: E402
from .parse_document import parse_document  # noqa: E402
from .retrieve_evidence import retrieve_evidence  # noqa: E402
from .select_body_region import select_region  # noqa: E402
from .write_report import write_report  # noqa: E402


_GEMINI_BIVALVE_TARGET_PROMPT = r"""You are given a JSON file containing ordered chunks from one paleontological article.

TASK
Identify every taxon in Class Bivalvia (bivalves) that is formally treated in the article.

SCOPE
- Include bivalve taxa with a formal heading or dedicated treatment.
- Include genus, subgenus, species, subspecies, variety, form, and open-nomenclature bivalve taxa.
- Include open nomenclature such as "?X sp.", "X sp.", "X cf. Y Author, year", or "X aff. Y Author, year" only when the article gives them a dedicated treatment.
- Exclude Brachiopoda, Gastropoda, Crustacea, Actinopterygii, and every other non-Bivalvia taxon.
- Exclude taxa that only occur in comparison, synonymy, old record, figure caption, locality list, or discussion unless the article formally treats them.
- Return the whole article result in one response.

VERBATIM FORMAT RULES
- verbatim_name must be copied character by character from the supplied chunk text.
- If the article writes "Genus X Author, year", copy exactly that complete heading.
- If author/year immediately follows a taxon name, include it exactly as written.
- Do not include figure numbers, page numbers, plate numbers, whole sentences, or adjacent text.
- scientific_name must be the normalized taxon name without rank word "Genus", author, or year.
- Do not invent, translate, normalize, or rewrite verbatim_name.

OUTPUT
Return exactly one JSON object and nothing else:
{"targets":[{"verbatim_name":"string","scientific_name":"string","taxon_level":"genus|subgenus|species|subspecies|variety|form|open_nomenclature"}]}
"""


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


def recognize_taxa_with_gemini_files(
    *,
    document_id: str,
    source_path: str,
    chunk_items: list[dict[str, Any]],
    chunks_json_path: Path,
    gemini_adapter: GeminiFilesHTTPAdapter,
) -> TaxonRecognition:
    """Use Gemini Files once on the complete chunk JSON to recognize targets."""

    file_uri = gemini_adapter.upload_json_file(
        chunks_json_path,
        display_name=f"{document_id}-build-chunks",
    )
    payload = gemini_adapter.complete_file(
        prompt=_GEMINI_BIVALVE_TARGET_PROMPT,
        file_uri=file_uri,
    )
    raw_targets = payload.get("targets", [])
    if not isinstance(raw_targets, list):
        raise ValueError("Gemini target response targets must be a list")
    merged_response = json.dumps(
        {
            "targets": raw_targets,
            "synonymy_and_history": [],
        },
        ensure_ascii=False,
    )
    return parse_taxon_recognition(
        merged_response,
        chunk_items=chunk_items,
        document_id=document_id,
        source_path=source_path,
    )


def _load_chunks_json(path: Path) -> tuple[str, list[dict[str, Any]]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"chunks JSON must be an object: {path}")

    chunk_items = payload.get("chunk_items")
    if not isinstance(chunk_items, list) or not chunk_items:
        raise ValueError(f"chunks JSON has no chunk_items: {path}")

    first_item = chunk_items[0]
    chunk_id = first_item.get("chunk_id") if isinstance(first_item, dict) else None
    if not isinstance(chunk_id, str) or "-chunk-" not in chunk_id:
        raise ValueError("cannot derive document_id from chunks JSON")
    document_id = chunk_id.split("-chunk-", 1)[0]
    return document_id, chunk_items


def _stage_paths(debug_dir: Path) -> dict[str, Path]:
    return {
        "parse_document": debug_dir / "01_parse_document.json",
        "select_body_region": debug_dir / "02_select_body_region.json",
        "build_chunks": debug_dir / "03_build_chunks.json",
        "recognize_taxa": debug_dir / "04_recognize_taxa_llm_swap.json",
        "locate_mentions": debug_dir / "05_locate_mentions_llm_swap.json",
        "build_scopes": debug_dir / "06_build_scopes_llm_swap.json",
        "retrieve_evidence": debug_dir / "07_retrieve_evidence_llm_swap.json",
        "extract_taxa": debug_dir / "08_extract_taxa_llm_swap.json",
    }


def run_swapped_pipeline(
    *,
    pdf_path: Path,
    debug: bool,
    debug_dir: Path = DEFAULT_DEBUG_DIR,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
) -> dict[str, Any]:
    """Run the swapped-LLM channel without changing the original pipeline."""

    load_env(ROOT / ".env")
    stage_paths = _stage_paths(debug_dir)

    def save_stage(stage: str, payload: Any) -> None:
        if debug:
            write_json_atomic(stage_paths[stage], payload)

    document = _run_stage(
        "parse_document",
        lambda: parse_document(pdf_path),
    )
    save_stage("parse_document", document_payload(document))

    region = _run_stage(
        "select_body_region",
        lambda: select_region(document),
    )
    save_stage("select_body_region", region.to_dict())

    chunks, chunk_items = _run_stage(
        "build_chunks",
        lambda: build_chunks(document, region),
    )
    chunks_json_path = stage_paths["build_chunks"]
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

    from powerpaleontology_embedding_adapter import (  # noqa: E402
        EmbeddingConfig,
        OllamaEmbeddingAdapter,
    )

    embedding_adapter = OllamaEmbeddingAdapter(
        config=EmbeddingConfig.from_env(),
    )
    try:
        with GeminiFilesHTTPAdapter(config=GeminiConfig.from_env()) as gemini_adapter:
            recognition = _run_stage(
                "recognize_taxa",
                lambda: recognize_taxa_with_gemini_files(
                    document_id=document.document_id,
                    source_path=document.source_path,
                    chunk_items=chunk_items,
                    chunks_json_path=chunks_json_path,
                    gemini_adapter=gemini_adapter,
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

    report_path = output_dir / f"{pdf_path.name}.llm_swap.full_extraction.json"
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
    return report


def _run_stage(stage: str, function) -> Any:
    try:
        return function()
    except Exception as error:
        raise PipelineError(stage, error) from error


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the swapped Gemini/GeoGPT extraction channel.",
    )
    parser.add_argument(
        "--pdf",
        type=Path,
        required=True,
        help="Input PDF path.",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Write swapped-channel intermediates under data/output/debug/.",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    report = run_swapped_pipeline(
        pdf_path=args.pdf,
        debug=args.debug,
    )
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

