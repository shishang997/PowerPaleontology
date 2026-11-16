from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from powerpaleontology_chunking import SemanticBlockChunker
from powerpaleontology_core import ParsedDocument
from powerpaleontology_embedding_adapter import (
    EmbeddingConfig,
    FakeEmbeddingAdapter,
    OllamaEmbeddingAdapter,
)
from powerpaleontology_mineru_adapter.fake import FakeMinerUAdapter
from powerpaleontology_storage import ChromaVectorStore, StorageConfig


ROOT = Path(__file__).resolve().parents[1]


def load_env(path: Path) -> None:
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
        description="Run PDF parsing, chunking, embedding, and Chroma storage."
    )
    parser.add_argument(
        "--pdf",
        type=Path,
        default=ROOT / "data" / "1.pdf",
        help="PDF file to process.",
    )
    parser.add_argument(
        "--adapter",
        choices=["fake", "mineru"],
        default="fake",
        help="Use fake parsing for an offline run, or MinerU for real PDF parsing.",
    )
    parser.add_argument(
        "--embedding",
        choices=["fake", "ollama"],
        default="fake",
        help="Use the deterministic fake embedding or local Ollama.",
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
        "--embedding-model",
        default=None,
        help="Override the embedding model name written into Chroma metadata.",
    )
    parser.add_argument(
        "--search-limit",
        type=int,
        default=5,
        help="How many nearest chunks to print after storing.",
    )
    parser.add_argument(
        "--vector-preview",
        type=int,
        default=8,
        help="How many vector values to show for each chunk.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Write a JSON report to this path instead of printing only to stdout.",
    )
    return parser


def parse_pdf(pdf_path: Path, adapter_name: str) -> ParsedDocument:
    if adapter_name == "fake":
        return FakeMinerUAdapter().parse_file(pdf_path)

    from powerpaleontology_mineru_adapter.adapter import MinerUAdapterImpl

    with MinerUAdapterImpl.from_env() as adapter:
        return adapter.parse_file(pdf_path)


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


def main() -> None:
    load_env(ROOT / ".env")
    args = build_parser().parse_args()

    pdf_path = args.pdf.expanduser().resolve()
    if not pdf_path.is_file():
        raise FileNotFoundError(f"PDF file does not exist: {pdf_path}")

    document = parse_pdf(pdf_path, args.adapter)
    chunks = SemanticBlockChunker().chunk_document(document)
    if not chunks:
        raise RuntimeError("No chunks were generated from the PDF")

    embedding, embedding_model = build_embedding(args.embedding)
    if args.embedding_model:
        embedding_model = args.embedding_model

    vectors = embedding.embed_chunks(chunks)
    close_embedding(embedding)
    if len(vectors) != len(chunks):
        raise RuntimeError("Embedding count does not match chunk count")

    storage_config = StorageConfig(
        persist_directory=args.persist_dir.expanduser().resolve(),
        collection_name=args.collection,
        embedding_dimension=len(vectors[0]),
    )
    with ChromaVectorStore(config=storage_config) as store:
        stored_ids = store.upsert_chunks(
            chunks=chunks,
            vectors=vectors,
            embedding_model=embedding_model,
            metadata_extra={"source_path": document.source_path},
        )

        search_results = store.search(
            query_vector=vectors[0],
            limit=min(args.search_limit, len(chunks)),
            where={"document_id": document.document_id},
        )

        chunk_reports: list[dict[str, Any]] = []
        for index, (chunk, vector) in enumerate(
            zip(chunks, vectors, strict=True), start=1
        ):
            chunk_reports.append(
                {
                    "sequence": index,
                    "chunk_id": chunk.chunk_id,
                    "document_id": chunk.document_id,
                    "page_no": chunk.page_no,
                    "section": chunk.section,
                    "block_ids": chunk.block_ids,
                    "embedding_model": embedding_model,
                    "vector_dimension": len(vector),
                    "vector_preview": [
                        round(float(value), 6) for value in vector[: args.vector_preview]
                    ],
                    "text": chunk.text,
                }
            )

        report: dict[str, Any] = {
            "document_id": document.document_id,
            "source_path": document.source_path,
            "title": document.title,
            "chunk_count": len(chunks),
            "stored_count": len(stored_ids),
            "persist_directory": str(storage_config.persist_directory),
            "collection": storage_config.collection_name,
            "embedding_model": embedding_model,
            "embedding_dimension": len(vectors[0]),
            "chunks": chunk_reports,
            "nearest_to_first_chunk": [
                {
                    "chunk_id": result.chunk_id,
                    "document_id": result.document_id,
                    "page_no": result.page_no,
                    "distance": result.distance,
                    "score": result.score,
                    "text": result.text,
                }
                for result in search_results
            ],
        }

    if args.output:
        output_path = args.output.expanduser().resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    summary = {
        "document_id": report["document_id"],
        "chunks": report["chunk_count"],
        "stored": report["stored_count"],
        "collection": report["collection"],
        "persist_directory": report["persist_directory"],
        "embedding_model": report["embedding_model"],
        "embedding_dimension": report["embedding_dimension"],
        "first_chunk": {
            "chunk_id": chunk_reports[0]["chunk_id"],
            "text": chunk_reports[0]["text"][:160],
            "vector_preview": chunk_reports[0]["vector_preview"],
        },
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.output:
        print(f"Full report written to: {output_path}")


if __name__ == "__main__":
    main()
