from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import run_full_document_extraction as pipeline

from powerpaleontology_extraction import (
    TAXON_LEVELS,
    build_sentence_index,
    build_mention_index,
    build_taxon_evidence_pack,
    build_taxon_extraction_prompt,
    parse_evidence_units,
    parse_taxon_extraction,
)
from powerpaleontology_extraction.sentence_retrieval import SentenceHybridRetriever
from powerpaleontology_geogpt_adapter import (
    FakeGeoGPTAdapter,
    GeoGPTConfig,
    GeoGPTHTTPAdapter,
)
from powerpaleontology_storage import ChromaVectorStore, StorageConfig


TARGET_TAXON = "Claraia concentrica"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Extract Claraia concentrica with the current evidence pipeline."
    )
    parser.add_argument(
        "--discovered",
        type=Path,
        default=ROOT / "data" / "1.pdf.discovered_taxa.json",
    )
    parser.add_argument("--persist-dir", type=Path, default=ROOT / "chroma_data")
    parser.add_argument("--collection", default="powerpaleontology_chunks")
    parser.add_argument("--embedding", choices=["fake", "ollama"], default="fake")
    parser.add_argument("--geogpt", choices=["fake", "real"], default="fake")
    parser.add_argument("--no-proxy", action="store_true")
    parser.add_argument("--context-radius", type=int, default=2)
    parser.add_argument("--sentence-top-k", type=int, default=12)
    parser.add_argument("--max-evidence-units", type=int, default=18)
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "data" / "1.pdf.claraia_concentrica_extraction.json",
    )
    return parser


def write_json(payload: dict[str, Any], path: Path) -> None:
    pipeline.write_json_atomic(payload, path)


def main() -> None:
    args = build_parser().parse_args()
    started = time.monotonic()
    pipeline.load_env(ROOT / ".env")

    discovered_path = args.discovered.expanduser().resolve()
    report = pipeline.load_discovery_report(discovered_path)
    selected_taxa, _ = pipeline.select_target_taxa(
        report,
        allowed_levels=set(TAXON_LEVELS),
        target_taxa={TARGET_TAXON.casefold()},
        limit=1,
    )
    if not selected_taxa:
        raise ValueError(f"Target taxon was not found: {TARGET_TAXON}")

    taxon = selected_taxa[0]
    document_id = pipeline.taxon_document_id(taxon, report)
    output_path = args.output.expanduser().resolve()
    embedding, embedding_model = pipeline.build_embedding(args.embedding)
    adapter: FakeGeoGPTAdapter | GeoGPTHTTPAdapter | None = None
    raw_response: str | None = None
    parse_error: str | None = None
    extraction_payload: dict[str, Any] | None = None
    prompt = ""
    prompt_chars = 0
    evidence_units: list[Any] = []
    evidence_pack: dict[str, Any] = {}

    try:
        if args.geogpt == "fake":
            adapter = FakeGeoGPTAdapter()
        else:
            config = GeoGPTConfig.from_env()
            if args.no_proxy:
                config = replace(config, trust_env=False)
            adapter = GeoGPTHTTPAdapter(config=config)

        storage_config = StorageConfig(
            persist_directory=args.persist_dir.expanduser().resolve(),
            collection_name=args.collection,
            embedding_dimension=embedding.get_dimension(),
        )
        with ChromaVectorStore(config=storage_config) as store:
            chunks = store.get_chunks(where={"document_id": document_id})
            if not chunks:
                raise ValueError("No indexed chunks were found for Claraia concentrica")

            sentences = build_sentence_index(chunks)
            mentions = build_mention_index(
                report=report,
                chunks=chunks,
                sentences=sentences,
            )
            retriever = SentenceHybridRetriever(
                sentences=sentences,
                embedding_adapter=embedding,
            )
            retrieval_results = retriever.retrieve(
                query=TARGET_TAXON,
                limit=args.sentence_top_k,
            )
            evidence_pack = build_taxon_evidence_pack(
                target_taxon=TARGET_TAXON,
                taxon_level=pipeline.taxon_level(taxon),
                mentions=mentions,
                sentences=sentences,
                context_radius=args.context_radius,
                retrieval_results=retrieval_results,
            )
            role_priority = {"direct": 0, "comparison": 1, "section_context": 2}
            selected_pack_units = sorted(
                evidence_pack["units"],
                key=lambda item: (
                    role_priority.get(item.get("role"), 3),
                    item.get("page_no", 0),
                    item.get("char_start", 0),
                ),
            )[: args.max_evidence_units]
            evidence_units = parse_evidence_units(selected_pack_units)
            prompt = build_taxon_extraction_prompt(
                TARGET_TAXON,
                document_id,
                evidence_units=evidence_units,
            )
            prompt_chars = len(prompt)

        raw_response = adapter.complete(prompt)
        try:
            extraction = parse_taxon_extraction(
                raw_response,
                evidence_units=evidence_units,
                target_taxon=TARGET_TAXON,
            )
            extraction_payload = extraction.model_dump(mode="json")
        except Exception as error:
            parse_error = f"{type(error).__name__}: {error}"

        elapsed = time.monotonic() - started
        payload: dict[str, Any] = {
            "version": 1,
            "kind": "focused_taxon_extraction_test",
            "target_taxon": TARGET_TAXON,
            "discovered_taxon_level": pipeline.taxon_level(taxon),
            "document_id": document_id,
            "embedding_model": embedding_model,
            "embedding": args.embedding,
            "geogpt": args.geogpt,
            "context_radius": args.context_radius,
            "sentence_top_k": args.sentence_top_k,
            "max_evidence_units": args.max_evidence_units,
            "prompt_chars": prompt_chars,
            "elapsed_seconds": elapsed,
            "status": "success" if extraction_payload else "failure",
            "parse_error": parse_error,
            "extraction": extraction_payload,
            "evidence_units": [item.model_dump(mode="json") for item in evidence_units],
            "evidence_pack": evidence_pack,
            "raw_response": raw_response,
        }
        write_json(payload, output_path)
        print(
            json.dumps(
                {
                    "output": str(output_path),
                    "status": payload["status"],
                    "parse_error": parse_error,
                    "elapsed_seconds": elapsed,
                    "prompt_chars": prompt_chars,
                    "evidence_units_sent": len(evidence_units),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    finally:
        if adapter is not None:
            close = getattr(adapter, "close", None)
            if callable(close):
                close()
        pipeline.close_embedding(embedding)


if __name__ == "__main__":
    main()
