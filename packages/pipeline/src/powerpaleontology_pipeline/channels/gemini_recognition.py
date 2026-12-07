from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Protocol

from powerpaleontology_document import (
    build_chunks,
    parse_document,
    parse_document_json,
    select_body_region,
)
from powerpaleontology_document.provenance import document_payload
from powerpaleontology_extraction import (
    TaxonRecognition,
    parse_taxon_recognition,
)
from powerpaleontology_gemini_adapter import (
    GeminiConfig,
    GeminiFilesHTTPAdapter,
)

from ..bootstrap import ROOT, load_env
from ..errors import PipelineError
from ..state import DEFAULT_DEBUG_DIR, write_json_atomic


GEMINI_TARGET_PROMPT = r"""You are given a JSON file containing ordered chunks from one paleontological article.

TASK
Identify every formally treated taxon in the article, regardless of phylum or class.

SCOPE
- Include genus, subgenus, species, subspecies, variety, form, and open-nomenclature taxa.
- Include open nomenclature such as "?X sp.", "X sp.", "X cf. Y Author, year", or "X aff. Y Author, year" only when the article gives them a dedicated treatment.
- Exclude taxa that only occur in comparison, synonymy, old record, figure caption, locality list, or discussion unless the article formally treats them.
- Return the whole article result in one response.

VERBATIM FORMAT RULES
- verbatim_name must be copied character by character from the supplied chunk text.
- If the article writes "Genus X Author, year", copy exactly that complete heading.
- If author/year immediately follows a taxon name, include it exactly as written.
- Do not include figure numbers, page numbers, plate numbers, whole sentences, or adjacent text.
- scientific_name must be the normalized taxon name without rank word "Genus", author, or year.
- Preserve "sp.", "cf.", and "aff." in scientific_name.
- Do not invent, translate, normalize, or rewrite verbatim_name.

ANCHOR RULES
- chunk_id must identify the chunk that starts the formal treatment of the target.
- A formal treatment starts at a heading such as "Genus X", "X sp. nov.", "X cf. Y", "X aff. Y", or "X sp.", or at its first dedicated treatment block such as Type species, Type material, Material, Description, Remarks, Occurrence, or Measurements.
- Never use an introduction, abstract, faunal list, stratigraphic summary, palaeoecological discussion, figure caption, synonymy list, or ordinary discussion sentence as the anchor chunk.
- If a genus heading and an open-nomenclature species-level treatment both exist, return them as two separate targets.

Example:
BAD anchor: introduction sentence "the most common invertebrates are Solemya sp."
GOOD anchor: dedicated treatment heading "Solemya sp. Fig. 6."

OUTPUT
Return exactly one JSON object and nothing else:
{"targets":[{"chunk_id":"string","verbatim_name":"string","scientific_name":"string","taxon_level":"genus|subgenus|species|subspecies|variety|form"}]}
"""


class GeminiFilesJSONAdapter(Protocol):
    def upload_json_file(self, path: Path, **kwargs: Any) -> str: ...

    def complete_file(self, **kwargs: Any) -> dict[str, Any]: ...

    def close(self) -> None: ...


def _stage_paths(debug_dir: Path) -> dict[str, Path]:
    return {
        "parse_document": debug_dir / "01_parse_document.json",
        "select_body_region": debug_dir / "02_select_body_region.json",
        "build_chunks": debug_dir / "03_build_chunks.json",
        "recognize_taxa": debug_dir / "04_recognize_taxa.json",
    }


def recognize_taxa_with_gemini_files(
    *,
    document_id: str,
    source_path: str,
    chunk_items: list[dict[str, Any]],
    chunks_json_path: Path,
    gemini_adapter: GeminiFilesJSONAdapter,
) -> TaxonRecognition:
    """Use Gemini Files once on the complete chunk JSON to recognize targets."""

    file_uri = gemini_adapter.upload_json_file(
        chunks_json_path,
        display_name=f"{document_id}-build-chunks",
    )
    payload = gemini_adapter.complete_file(
        prompt=GEMINI_TARGET_PROMPT,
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


def run_gemini_recognition(
    *,
    document_json_path: Path | None = None,
    pdf_path: Path | None = None,
    debug: bool,
    debug_dir: Path = DEFAULT_DEBUG_DIR,
    gemini_adapter: GeminiFilesJSONAdapter | None = None,
) -> TaxonRecognition:
    """Run parse, body-region, chunking and Gemini recognition stages.

    Prefer ``document_json_path`` for the local MinerU JSON workflow.  The
    legacy ``pdf_path`` argument remains available for remote MinerU results.
    """

    load_env(ROOT / ".env")
    stage_paths = _stage_paths(debug_dir)
    if (document_json_path is None) == (pdf_path is None):
        raise ValueError("Provide exactly one of document_json_path or pdf_path")

    def save_stage(stage: str, payload: Any) -> None:
        if debug:
            write_json_atomic(stage_paths[stage], payload)

    try:
        if document_json_path is not None:
            document = parse_document_json(document_json_path)
        else:
            assert pdf_path is not None
            document = parse_document(pdf_path)
    except Exception as error:
        raise PipelineError("parse_document", error) from error
    save_stage("parse_document", document_payload(document))

    try:
        region = select_body_region(document)
    except Exception as error:
        raise PipelineError("select_body_region", error) from error
    save_stage("select_body_region", region.to_dict())

    try:
        chunks, chunk_items = build_chunks(document, region)
    except Exception as error:
        raise PipelineError("build_chunks", error) from error
    chunks_payload = {
        "chunk_items": chunk_items,
    }
    chunks_json_path = stage_paths["build_chunks"]
    write_json_atomic(chunks_json_path, chunks_payload)

    adapter_context = (
        None if gemini_adapter is not None
        else GeminiFilesHTTPAdapter(config=GeminiConfig.from_env())
    )
    active_adapter = gemini_adapter or adapter_context
    try:
        try:
            recognition = recognize_taxa_with_gemini_files(
                document_id=document.document_id,
                source_path=document.source_path,
                chunk_items=chunk_items,
                chunks_json_path=chunks_json_path,
                gemini_adapter=active_adapter,
            )
        except Exception as error:
            raise PipelineError("recognize_taxa", error) from error
    finally:
        if adapter_context is not None:
            adapter_context.close()
    save_stage("recognize_taxa", recognition.to_dict())
    return recognition
