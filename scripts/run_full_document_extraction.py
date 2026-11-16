from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from dataclasses import dataclass
from pathlib import Path
import tempfile
from typing import Any, Sequence


ROOT = Path(__file__).resolve().parents[1]
for package_name in (
    "core",
    "chunking",
    "embedding_adapter",
    "extraction",
    "geogpt_adapter",
    "mineru_adapter",
    "retrieval",
    "storage",
):
    package_src = ROOT / "packages" / package_name / "src"
    if package_src.is_dir():
        sys.path.insert(0, str(package_src))

from powerpaleontology_embedding_adapter import (
    EmbeddingConfig,
    FakeEmbeddingAdapter,
    OllamaEmbeddingAdapter,
)
from powerpaleontology_extraction import (
    TAXON_LEVELS,
    TaxonExtraction,
    TaxonExtractionParseError,
    build_mention_index,
    build_sentence_index,
    build_taxon_evidence_pack,
    build_taxon_extraction_prompt,
    collect_evidence_validation_warnings,
    parse_evidence_units,
    parse_taxon_extraction,
    serialize_mention_index,
)
from powerpaleontology_geogpt_adapter import (
    FakeGeoGPTAdapter,
    GeoGPTConfig,
    GeoGPTHTTPAdapter,
    GeoGPTInputError,
    GeoGPTModelError,
)
from powerpaleontology_extraction.sentence_retrieval import (
    SentenceHybridRetriever,
)
from powerpaleontology_storage import (
    ChromaVectorStore,
    StorageConfig,
    VectorDimensionMismatchError,
    VectorStoreError,
)


def load_env(path: Path) -> None:
    """加载项目根目录的简单 KEY=VALUE 环境变量文件。"""

    if not path.exists():
        return

    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {chr(34), chr(39)}:
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Extract structured records for every candidate taxon in a "
            "discover_taxa report."
        )
    )
    parser.add_argument(
        "--discovered",
        type=Path,
        default=ROOT / "data" / "1.pdf.discovered_taxa.json",
        help="discovered_taxa report from scripts/discover_taxa.py.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help=(
            "Output JSON path; defaults to replacing "
            ".discovered_taxa.json with .full_extraction.json."
        ),
    )
    parser.add_argument(
        "--persist-dir",
        type=Path,
        default=ROOT / "chroma_data",
        help="Chroma persistent storage directory.",
    )
    parser.add_argument(
        "--collection",
        default="powerpaleontology_chunks",
        help="Chroma collection name.",
    )
    parser.add_argument(
        "--embedding",
        choices=["fake", "ollama"],
        default="fake",
        help="Embedding used for semantic retrieval.",
    )
    parser.add_argument(
        "--embedding-model",
        default=None,
        help="Override the embedding model name written into the report.",
    )
    parser.add_argument(
        "--top-k",
        type=int,
        default=8,
        help="Number of evidence chunks sent to GeoGPT for each taxon.",
    )
    parser.add_argument(
        "--candidate-limit",
        type=int,
        default=20,
        help="Candidate count for each retrieval source.",
    )
    parser.add_argument(
        "--taxon-levels",
        default=",".join(TAXON_LEVELS),
        help=(
            "Comma-separated taxon levels to extract. Defaults to all levels "
            "supported by the current TaxonExtraction schema."
        ),
    )
    parser.add_argument(
        "--target-taxa",
        default=None,
        help=(
            "Optional comma-separated normalized names to extract, for example "
            "'Claraia,Claraia concentrica'."
        ),
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Maximum number of taxa to process after filtering.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Select taxa and write the report without calling GeoGPT.",
    )
    parser.add_argument(
        "--geogpt",
        choices=["real", "fake"],
        default="real",
        help="Use the real GeoGPT API or an offline fake adapter.",
    )
    parser.add_argument(
        "--no-proxy",
        action="store_true",
        help="Ignore HTTP_PROXY/HTTPS_PROXY for the GeoGPT request.",
    )
    parser.add_argument(
        "--context-radius",
        type=int,
        default=2,
        help="Number of neighboring sentences to add around each target mention.",
    )
    parser.add_argument(
        "--max-evidence-units",
        type=int,
        default=18,
        help="Maximum number of sentence-level evidence units per prompt.",
    )
    parser.add_argument(
        "--mention-index-output",
        type=Path,
        default=None,
        help=(
            "Mention index JSON path; defaults to replacing "
            ".discovered_taxa.json with .mention_index.json."
        ),
    )
    parser.add_argument(
        "--sentence-top-k",
        type=int,
        default=12,
        help="Number of supplemental sentence-level retrieval units per taxon.",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=3,
        help="Number of GeoGPT extraction workers. Each taxon remains a separate prompt.",
    )
    parser.add_argument(
        "--checkpoint",
        type=Path,
        default=None,
        help=(
            "Checkpoint JSON path; defaults to replacing the output suffix "
            "with .partial.json."
        ),
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Reuse successful results and cached model outputs from a matching checkpoint.",
    )
    return parser


def build_embedding(
    embedding_name: str,
) -> tuple[FakeEmbeddingAdapter | OllamaEmbeddingAdapter, str]:
    if embedding_name == "fake":
        return FakeEmbeddingAdapter(dimension=384), "fake-all-minilm"

    config = EmbeddingConfig.from_env()
    return OllamaEmbeddingAdapter(config=config), config.model_name


def close_embedding(
    embedding: FakeEmbeddingAdapter | OllamaEmbeddingAdapter,
) -> None:
    close = getattr(embedding, "close", None)
    if callable(close):
        close()


@dataclass(frozen=True)
class ExtractionJob:
    """一个独立的、可并发执行的类群抽取任务。"""

    key: str
    taxon: dict[str, Any]
    document_id: str
    prompt: str
    prompt_hash: str
    evidence_units: list[Any]
    evidence_pack: dict[str, Any]


def write_json_atomic(payload: dict[str, Any], output_path: Path) -> None:
    """原子写入 JSON，避免并发/中断产生半截 checkpoint。"""

    output_path = output_path.expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{output_path.name}.",
        suffix=".tmp",
        dir=str(output_path.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, output_path)
    except Exception:
        Path(temporary_name).unlink(missing_ok=True)
        raise


def _sha256_json(payload: Any) -> str:
    rendered = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(rendered.encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def checkpoint_fingerprint(
    args: argparse.Namespace,

    discovered_path: Path,
    selected_taxa: Sequence[dict[str, Any]],
) -> str:
    """checkpoint 只在同一输入与配置下允许 resume。"""

    return _sha256_json(
        {
            "discovered_sha256": _sha256_file(discovered_path),
            "collection": args.collection,
            "persist_directory": str(args.persist_dir.expanduser().resolve()),
            "embedding": args.embedding,
            "embedding_model": args.embedding_model,
            "geogpt": args.geogpt,
            "dry_run": args.dry_run,
            "context_radius": args.context_radius,
            "max_evidence_units": args.max_evidence_units,
            "sentence_top_k": args.sentence_top_k,
            "selected_taxa": [
                [
                    taxon_document_id(taxon, report={}),
                    taxon_name(taxon),
                    taxon_level(taxon),
                ]
                for taxon in selected_taxa
            ],
        }
    )


def load_checkpoint(path: Path, fingerprint: str) -> dict[str, Any] | None:
    """加载匹配 fingerprint 的 checkpoint；不匹配或损坏时返回 None。"""

    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, OSError):
        return None
    if (
        not isinstance(payload, dict)
        or payload.get("version") != 1
        or payload.get("fingerprint") != fingerprint
    ):
        return None
    return payload


def raw_response_cache_from_checkpoint(
    checkpoint: dict[str, Any] | None,
    *,
    geogpt: str,
) -> dict[str, dict[str, Any]]:
    if checkpoint is None:
        return {}
    entries = checkpoint.get("prompt_response_cache", {})
    if not isinstance(entries, dict):
        return {}
    return {
        key: value
        for key, value in entries.items()
        if isinstance(value, dict)
        and value.get("geogpt") == geogpt
        and isinstance(value.get("raw_response"), str)
    }


def write_checkpoint(
    path: Path,
    *,
    fingerprint: str,
    results: dict[str, dict[str, Any]],
    raw_response_cache: dict[str, dict[str, Any]],
    human_review_results: list[dict[str, Any]],
) -> None:
    write_json_atomic(
        {
            "version": 1,
            "fingerprint": fingerprint,
            "completed_results": results,
            "prompt_response_cache": raw_response_cache,
            "human_review_results": human_review_results,
        },
        path,
    )


def taxon_job_key(
    document_id: str,
    taxon: dict[str, Any],
    *,
    sequence: int,
) -> str:
    return "|".join(
        (
            f"{sequence:04d}",
            document_id,
            taxon_name(taxon),
            taxon_level(taxon),
        )
    )


def run_extraction_job(
    job: ExtractionJob,
    *,
    adapter: FakeGeoGPTAdapter | GeoGPTHTTPAdapter,
    raw_response_cache: dict[str, dict[str, Any]],
    geogpt: str,
) -> tuple[str, dict[str, Any], str | None, list[dict[str, Any]]]:
    """执行一个类群任务；返回 key、结果、新 raw response 和 human review。"""

    cached = raw_response_cache.get(job.prompt_hash)
    if cached is not None and cached.get("geogpt") == geogpt:
        raw_response = cached["raw_response"]
        cache_status = "hit"
    else:
        raw_response = adapter.complete(job.prompt)
        cache_status = "miss"

    extraction = parse_taxon_extraction(
        raw_response,
        evidence_units=job.evidence_units,
        target_taxon=taxon_name(job.taxon),
    )
    validation_warnings = collect_evidence_validation_warnings(
        extraction,
        evidence_units=job.evidence_units,
        target_taxon=taxon_name(job.taxon),
    )
    human_review_entries = [
        {
            "document_id": job.document_id,
            "target_taxon": taxon_name(job.taxon),
            "reason": warning.code,
            "warning": warning.model_dump(mode="json"),
        }
        for warning in validation_warnings
    ]
    result = build_success_result(
        taxon=job.taxon,
        document_id=job.document_id,
        extraction=extraction,
        evidence_units=job.evidence_units,
        evidence_pack=job.evidence_pack,
        validation_warnings=validation_warnings,
        prompt_hash=job.prompt_hash,
        cache_status=cache_status,
    )
    return (
        job.key,
        result,
        raw_response if cache_status == "miss" else None,
        human_review_entries,
    )


def load_discovery_report(path: Path) -> dict[str, Any]:
    resolved_path = path.expanduser().resolve()
    if not resolved_path.is_file():
        raise FileNotFoundError(f"Discovery report does not exist: {resolved_path}")

    try:
        payload = json.loads(resolved_path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as error:
        raise ValueError(f"Discovery report is not valid JSON: {resolved_path}") from error

    if not isinstance(payload, dict):
        raise ValueError(f"Discovery report must be a JSON object: {resolved_path}")

    unique_taxa = payload.get("unique_taxa")
    if not isinstance(unique_taxa, list):
        raise ValueError("Discovery report has no unique_taxa list")

    return payload


def taxon_document_id(
    taxon: dict[str, Any],
    report: dict[str, Any],
) -> str:
    document_id = taxon.get("document_id") or report.get("document_id")
    return document_id.strip() if isinstance(document_id, str) else ""


def taxon_name(taxon: dict[str, Any]) -> str:
    name = taxon.get("normalized_name") or taxon.get("raw_name")
    return name.strip() if isinstance(name, str) else ""


def taxon_level(taxon: dict[str, Any]) -> str:
    level = taxon.get("taxon_level")
    return level.strip().casefold() if isinstance(level, str) else ""


def parse_csv_values(value: str | None) -> set[str]:
    if not value:
        return set()
    return {item.strip().casefold() for item in value.split(",") if item.strip()}


def select_target_taxa(
    report: dict[str, Any],
    *,
    allowed_levels: set[str],
    target_taxa: set[str] | None = None,
    limit: int | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    selected: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for item in report.get("unique_taxa", []):
        if not isinstance(item, dict):
            continue

        name = taxon_name(item)
        document_id = taxon_document_id(item, report)
        level = taxon_level(item)

        if not name or not document_id:
            skipped.append(
                {
                    "taxon": name or None,
                    "taxon_level": level or None,
                    "reason": "missing normalized_name or document_id",
                }
            )
            continue

        if level not in allowed_levels:
            skipped.append(
                {
                    "document_id": document_id,
                    "taxon": name,
                    "taxon_level": level or None,
                    "reason": "taxon_level is not supported by TaxonExtraction",
                }
            )
            continue

        if target_taxa is not None and name.casefold() not in target_taxa:
            skipped.append(
                {
                    "document_id": document_id,
                    "taxon": name,
                    "taxon_level": level,
                    "reason": "not selected by --target-taxa",
                }
            )
            continue

        selected.append(item)

    if limit is not None:
        selected = selected[:limit]

    return selected, skipped


def group_taxa_by_document(
    taxa: list[dict[str, Any]],
    report: dict[str, Any],
) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for taxon in taxa:
        document_id = taxon_document_id(taxon, report)
        grouped[document_id].append(taxon)
    return dict(grouped)


def count_non_null_leaf_fields(value: Any) -> int:
    if isinstance(value, dict):
        return sum(
            count_non_null_leaf_fields(item)
            for item in value.values()
        )
    if isinstance(value, list):
        return sum(
            count_non_null_leaf_fields(item)
            for item in value
        )
    return 1


def extraction_summary(extraction: TaxonExtraction) -> dict[str, Any]:
    payload = extraction.record.model_dump(mode="json", exclude_none=True)
    return {
        "scientific_name": extraction.record.scientific_name,
        "taxon_level": extraction.record.taxon_level,
        "non_null_field_count": count_non_null_leaf_fields(payload),
        "evidence_path_count": len(extraction.evidence),
        "cited_chunk_count": len(
            {
                citation.chunk_id
                for citations in extraction.evidence.values()
                for citation in citations
            }
        ),
    }


def classify_failure(error: Exception) -> str:
    if isinstance(error, GeoGPTModelError):
        return "geogpt_model_error"
    if isinstance(error, GeoGPTInputError):
        return "geogpt_input_error"
    if isinstance(error, TaxonExtractionParseError):
        return "model_output_validation"
    if isinstance(error, VectorDimensionMismatchError):
        return "retrieval_configuration"
    if isinstance(error, VectorStoreError):
        return "retrieval_error"
    if isinstance(error, ValueError):
        return "extraction_input_error"
    return "unknown_error"


def make_failure_result(
    *,
    taxon: dict[str, Any],
    document_id: str,
    failure_class: str,
    failure_reason: str,
) -> dict[str, Any]:
    return {
        "document_id": document_id,
        "target_taxon": taxon_name(taxon),
        "discovered_taxon_level": taxon_level(taxon),
        "status": "failure",
        "failure_class": failure_class,
        "failure_reason": failure_reason,
        "discovery_evidence": taxon.get("evidence", []),
        "extraction": None,
        "extraction_summary": None,
        "evidence_contexts": [],
    }


def build_success_result(
    *,
    taxon: dict[str, Any],
    document_id: str,
    extraction: TaxonExtraction,
    evidence_units: list[Any],
    evidence_pack: dict[str, Any],
    validation_warnings: tuple[Any, ...],
    prompt_hash: str,
    cache_status: str,
) -> dict[str, Any]:
    summary = extraction_summary(extraction)
    return {
        "document_id": document_id,
        "target_taxon": taxon_name(taxon),
        "discovered_taxon_level": taxon_level(taxon),
        "status": "success",
        "information_status": (
            "has_information"
            if summary["non_null_field_count"] > 0
            else "no_information_extracted"
        ),
        "failure_class": None,
        "failure_reason": None,
        "discovery_evidence": taxon.get("evidence", []),
        "extraction": extraction.model_dump(mode="json"),
        "extraction_summary": summary,
        "evidence_units": [
            unit.model_dump(mode="json") for unit in evidence_units
        ],
        "evidence_pack": evidence_pack,
        "prompt_hash": prompt_hash,
        "response_cache_status": cache_status,
        "validation_warnings": [
            warning.model_dump(mode="json") for warning in validation_warnings
        ],
    }


def write_report(report: dict[str, Any], output_path: Path) -> None:
    write_json_atomic(report, output_path)


def main() -> None:
    """执行第六阶段的并发抽取流程，并支持中断后恢复。"""

    started_at = time.monotonic()
    load_env(ROOT / ".env")
    args = build_parser().parse_args()

    requested_levels = parse_csv_values(args.taxon_levels)
    allowed_levels = requested_levels & set(TAXON_LEVELS)
    if not allowed_levels:
        raise ValueError(
            "No supported taxon levels were selected; supported levels: "
            + ", ".join(TAXON_LEVELS)
        )
    if args.concurrency <= 0:
        raise ValueError("--concurrency must be greater than 0")

    target_taxa = parse_csv_values(args.target_taxa) or None
    discovered_path = args.discovered.expanduser().resolve()
    report = load_discovery_report(discovered_path)
    selected_taxa, skipped_taxa = select_target_taxa(
        report,
        allowed_levels=allowed_levels,
        target_taxa=target_taxa,
        limit=args.limit,
    )
    grouped_taxa = group_taxa_by_document(selected_taxa, report)

    if args.output is not None:
        output_path = args.output.expanduser().resolve()
    else:
        output_path = discovered_path.with_name(
            discovered_path.name.replace(
                ".discovered_taxa.json",
                ".full_extraction.json",
            )
        )
    if args.checkpoint is not None:
        checkpoint_path = args.checkpoint.expanduser().resolve()
    else:
        checkpoint_path = output_path.with_name(
            output_path.name.replace(".json", ".partial.json")
        )

    fingerprint = checkpoint_fingerprint(
        args,
        discovered_path=discovered_path,
        selected_taxa=selected_taxa,
    )
    checkpoint = load_checkpoint(checkpoint_path, fingerprint) if args.resume else None
    if checkpoint is None:
        results_by_key: dict[str, dict[str, Any]] = {}
        raw_response_cache: dict[str, dict[str, Any]] = {}
        human_review_results: list[dict[str, Any]] = []
    else:
        completed_results = checkpoint.get("completed_results")
        results_by_key = (
            {
                key: value
                for key, value in completed_results.items()
                if isinstance(key, str)
                and isinstance(value, dict)
                and value.get("status") in {"success", "dry_run"}
            }
            if isinstance(completed_results, dict)
            else {}
        )
        raw_response_cache = raw_response_cache_from_checkpoint(
            checkpoint,
            geogpt=args.geogpt,
        )
        review_results = checkpoint.get("human_review_results")
        human_review_results = (
            [item for item in review_results if isinstance(item, dict)]
            if isinstance(review_results, list)
            else []
        )

    embedding, embedding_model = build_embedding(args.embedding)
    if args.embedding_model:
        embedding_model = args.embedding_model

    ordered_keys: list[str] = []
    jobs: dict[str, ExtractionJob] = {}
    adapter: FakeGeoGPTAdapter | GeoGPTHTTPAdapter | None = None

    try:
        if not args.dry_run:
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
            for document_id in sorted(grouped_taxa):
                document_taxa = grouped_taxa[document_id]
                chunks = store.get_chunks(where={"document_id": document_id})
                if not chunks:
                    for taxon in document_taxa:
                        key = taxon_job_key(
                            document_id,
                            taxon,
                            sequence=len(ordered_keys),
                        )
                        ordered_keys.append(key)
                        results_by_key[key] = make_failure_result(
                            taxon=taxon,
                            document_id=document_id,
                            failure_class="no_indexed_chunks",
                            failure_reason=(
                                "No indexed chunks were found in the selected "
                                "Chroma collection."
                            ),
                        )
                    continue

                sentences = build_sentence_index(chunks)
                mentions = build_mention_index(
                    report=report,
                    chunks=chunks,
                    sentences=sentences,
                )
                sentence_retriever = SentenceHybridRetriever(
                    sentences=sentences,
                    embedding_adapter=embedding,
                )

                for taxon in document_taxa:
                    key = taxon_job_key(
                        document_id,
                        taxon,
                        sequence=len(ordered_keys),
                    )
                    ordered_keys.append(key)
                    if args.dry_run:
                        results_by_key[key] = {
                            "document_id": document_id,
                            "target_taxon": taxon_name(taxon),
                            "discovered_taxon_level": taxon_level(taxon),
                            "status": "dry_run",
                            "failure_class": None,
                            "failure_reason": None,
                            "discovery_evidence": taxon.get("evidence", []),
                            "extraction": None,
                            "extraction_summary": None,
                            "evidence_contexts": [],
                        }
                        continue

                    retrieval_results = sentence_retriever.retrieve(
                        query=taxon_name(taxon),
                        limit=args.sentence_top_k,
                    )
                    evidence_pack = build_taxon_evidence_pack(
                        target_taxon=taxon_name(taxon),
                        taxon_level=taxon_level(taxon),
                        mentions=mentions,
                        sentences=sentences,
                        context_radius=args.context_radius,
                        retrieval_results=retrieval_results,
                    )
                    evidence_units = parse_evidence_units(
                        evidence_pack["units"][: args.max_evidence_units]
                    )
                    prompt = build_taxon_extraction_prompt(
                        taxon_name(taxon),
                        document_id,
                        evidence_units=evidence_units,
                    )
                    prompt_hash = _sha256_json(prompt)
                    if key in results_by_key:
                        continue
                    jobs[key] = ExtractionJob(
                        key=key,
                        taxon=taxon,
                        document_id=document_id,
                        prompt=prompt,
                        prompt_hash=prompt_hash,
                        evidence_units=evidence_units,
                        evidence_pack=evidence_pack,
                    )

        if jobs:
            assert adapter is not None
            with ThreadPoolExecutor(max_workers=args.concurrency) as executor:
                futures = {
                    executor.submit(
                        run_extraction_job,
                        job,
                        adapter=adapter,
                        raw_response_cache=raw_response_cache,
                        geogpt=args.geogpt,
                    ): job.key
                    for job in jobs.values()
                }
                try:
                    for future in as_completed(futures):
                        key = futures[future]
                        try:
                            key, result, raw_response, review_entries = future.result()
                        except Exception as error:
                            job = jobs[key]
                            result = make_failure_result(
                                taxon=job.taxon,
                                document_id=job.document_id,
                                failure_class=classify_failure(error),
                                failure_reason=str(error),
                            )
                            raw_response = None
                            review_entries = []

                        results_by_key[key] = result
                        human_review_results.extend(review_entries)
                        if raw_response is not None:
                            raw_response_cache[jobs[key].prompt_hash] = {
                                "geogpt": args.geogpt,
                                "raw_response": raw_response,
                            }
                        write_checkpoint(
                            checkpoint_path,
                            fingerprint=fingerprint,
                            results=results_by_key,
                            raw_response_cache=raw_response_cache,
                            human_review_results=human_review_results,
                        )
                except BaseException:
                    write_checkpoint(
                        checkpoint_path,
                        fingerprint=fingerprint,
                        results=results_by_key,
                        raw_response_cache=raw_response_cache,
                        human_review_results=human_review_results,
                    )
                    raise

        results = []
        for key in ordered_keys:
            if key in results_by_key:
                results.append(results_by_key[key])
            else:
                taxon_key = key.split("|", 1)[-1]
                results.append(
                    make_failure_result(
                        taxon={},
                        document_id="",
                        failure_class="unknown_error",
                        failure_reason=f"No completed result for job {taxon_key}.",
                    )
                )

        success_results = [item for item in results if item["status"] == "success"]
        failure_results = [item for item in results if item["status"] == "failure"]
        failure_counts: dict[str, int] = defaultdict(int)
        for item in failure_results:
            failure_counts[item["failure_class"]] += 1

        information_counts: dict[str, int] = defaultdict(int)
        for item in success_results:
            information_counts[item["information_status"]] += 1

        full_report: dict[str, Any] = {
            "discovered_report_path": str(discovered_path),
            "persist_directory": str(args.persist_dir.expanduser().resolve()),
            "collection": args.collection,
            "embedding_model": embedding_model,
            "embedding": args.embedding,
            "geogpt": args.geogpt,
            "dry_run": args.dry_run,
            "evidence_mode": "mention_anchored_sentence_units",
            "context_radius": args.context_radius,
            "max_evidence_units": args.max_evidence_units,
            "sentence_top_k": args.sentence_top_k,
            "concurrency": args.concurrency,
            "checkpoint_path": str(checkpoint_path),
            "resumed": checkpoint is not None,
            "runtime_seconds": time.monotonic() - started_at,
            "top_k": args.top_k,
            "candidate_limit": args.candidate_limit,
            "allowed_taxon_levels": sorted(allowed_levels),
            "selected_taxon_count": len(selected_taxa),
            "skipped_taxon_count": len(skipped_taxa),
            "success_count": len(success_results),
            "failure_count": len(failure_results),
            "information_status_counts": dict(information_counts),
            "failure_reason_counts": dict(failure_counts),
            "results": results,
            "skipped_taxa": skipped_taxa,
            "human_review_results": human_review_results,
        }
        write_report(full_report, output_path)

        print(
            json.dumps(
                {
                    "output": str(output_path),
                    "checkpoint": str(checkpoint_path),
                    "selected_taxon_count": len(selected_taxa),
                    "success_count": len(success_results),
                    "failure_count": len(failure_results),
                    "information_status_counts": dict(information_counts),
                    "failure_reason_counts": dict(failure_counts),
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
        close_embedding(embedding)


if __name__ == "__main__":
    main()
