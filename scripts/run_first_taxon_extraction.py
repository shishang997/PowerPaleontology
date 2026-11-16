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
)
from powerpaleontology_extraction.sentence_retrieval import SentenceHybridRetriever
from powerpaleontology_geogpt_adapter import (
    FakeGeoGPTAdapter,
    GeoGPTConfig,
    GeoGPTHTTPAdapter,
)
from powerpaleontology_storage import ChromaVectorStore, StorageConfig


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Extract the first supported taxon and its descriptions from a "
            "discovered_taxa report. This is a single-taxon pipeline test."
        )
    )
    parser.add_argument(
        "--discovered",
        type=Path,
        default=ROOT / "data" / "1.pdf.discovered_taxa.json",
    )
    parser.add_argument(
        "--persist-dir",
        type=Path,
        default=ROOT / "chroma_data",
    )
    parser.add_argument(
        "--collection",
        default="powerpaleontology_chunks",
    )
    parser.add_argument(
        "--embedding",
        choices=["fake", "ollama"],
        default="fake",
    )
    parser.add_argument(
        "--geogpt",
        choices=["fake", "real"],
        default="fake",
    )
    parser.add_argument(
        "--no-proxy",
        action="store_true",
    )
    parser.add_argument(
        "--context-radius",
        type=int,
        default=2,
    )
    parser.add_argument(
        "--sentence-top-k",
        type=int,
        default=12,
    )
    parser.add_argument(
        "--max-evidence-units",
        type=int,
        default=18,
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "data" / "1.pdf.first_taxon_extraction.json",
    )
    return parser


def write_json(payload: dict[str, Any], path: Path) -> None:
    pipeline.write_json_atomic(payload, path)


def main() -> None:
    args = build_parser().parse_args()
    started = time.monotonic()
    pipeline.load_env(ROOT / ".env")

    allowed_levels = set(TAXON_LEVELS)
    discovered_path = args.discovered.expanduser().resolve()
    report = pipeline.load_discovery_report(discovered_path)
    selected_taxa, skipped_taxa = pipeline.select_target_taxa(
        report,
        allowed_levels=allowed_levels,
        limit=1,
    )
    if not selected_taxa:
        raise ValueError("No supported taxa were found in the discovery report")

    taxon = selected_taxa[0]
    target_taxon = pipeline.taxon_name(taxon)
    document_id = pipeline.taxon_document_id(taxon, report)
    key = pipeline.taxon_job_key(document_id, taxon, sequence=0)
    output_path = args.output.expanduser().resolve()
    embedding, embedding_model = pipeline.build_embedding(args.embedding)
    adapter: FakeGeoGPTAdapter | GeoGPTHTTPAdapter | None = None
    result: dict[str, Any] | None = None
    review_entries: list[dict[str, Any]] = []
    raw_response: str | None = None
    prompt = ""
    prompt_chars = 0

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
                raise ValueError(
                    "No indexed chunks were found for the first supported taxon"
                )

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
                query=target_taxon,
                limit=args.sentence_top_k,
            )
            evidence_pack = build_taxon_evidence_pack(
                target_taxon=target_taxon,
                taxon_level=pipeline.taxon_level(taxon),
                mentions=mentions,
                sentences=sentences,
                context_radius=args.context_radius,
                retrieval_results=retrieval_results,
            )
            evidence_units = parse_evidence_units(
                evidence_pack["units"][: args.max_evidence_units]
            )
            prompt = build_taxon_extraction_prompt(
                target_taxon,
                document_id,
                evidence_units=evidence_units,
            )
            prompt_chars = len(prompt)
            job = pipeline.ExtractionJob(
                key=key,
                taxon=taxon,
                document_id=document_id,
                prompt=prompt,
                prompt_hash=pipeline._sha256_json(prompt),
                evidence_units=evidence_units,
                evidence_pack=evidence_pack,
            )
            _, result, raw_response, review_entries = pipeline.run_extraction_job(
                job,
                adapter=adapter,
                raw_response_cache={},
                geogpt=args.geogpt,
            )

        elapsed = time.monotonic() - started
        payload: dict[str, Any] = {
            "version": 1,
            "kind": "first_supported_taxon_smoke_test",
            "discovered_report_path": str(discovered_path),
            "document_id": document_id,
            "target_taxon": target_taxon,
            "discovered_taxon_level": pipeline.taxon_level(taxon),
            "embedding_model": embedding_model,
            "embedding": args.embedding,
            "geogpt": args.geogpt,
            "context_radius": args.context_radius,
            "sentence_top_k": args.sentence_top_k,
            "max_evidence_units": args.max_evidence_units,
            "prompt_chars": prompt_chars,
            "elapsed_seconds": elapsed,
            "status": result["status"] if result else "failure",
            "result": result,
            "human_review_results": review_entries,
            "raw_response": raw_response,
        }
        write_json(payload, output_path)
        print(
            json.dumps(
                {
                    "output": str(output_path),
                    "target_taxon": target_taxon,
                    "status": payload["status"],
                    "elapsed_seconds": elapsed,
                    "prompt_chars": prompt_chars,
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
