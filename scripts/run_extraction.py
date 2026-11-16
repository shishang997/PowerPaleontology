from __future__ import annotations

import argparse
import hashlib
import json
import os
from dataclasses import replace
from pathlib import Path
import sys
from typing import Any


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

from powerpaleontology_chunking import SemanticBlockChunker
from powerpaleontology_core import Chunk
from powerpaleontology_embedding_adapter import (
    EmbeddingConfig,
    FakeEmbeddingAdapter,
    OllamaEmbeddingAdapter,
)
from powerpaleontology_extraction import (
    ExtractionRequest,
    TaxonExtraction,
    run_taxon_extraction,
)
from powerpaleontology_geogpt_adapter import (
    FakeGeoGPTAdapter,
    GeoGPTConfig,
    GeoGPTHTTPAdapter,
)
from powerpaleontology_retrieval import (
    BM25LexicalRetriever,
    HybridRetriever,
    LexicalDocument,
    RRFReranker,
    SemanticRetriever,
)
from powerpaleontology_storage import ChromaVectorStore, StorageConfig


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
        description="Extract taxon information from an indexed PDF using GeoGPT."
    )
    parser.add_argument(
        "--pdf",
        type=Path,
        default=ROOT / "data" / "1.pdf",
        help="PDF file under the data directory.",
    )
    parser.add_argument(
        "--target-taxon",
        default="Claraia",
        help="Taxon to extract from the selected PDF.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output JSON path; defaults to <pdf>.extraction.json.",
    )
    parser.add_argument(
        "--embedding",
        choices=["fake", "ollama"],
        default="ollama",
        help="Embedding used for semantic retrieval.",
    )
    parser.add_argument(
        "--embedding-model",
        default=None,
        help="Override the embedding model name in the report.",
    )
    parser.add_argument(
        "--persist-dir",
        type=Path,
        default=ROOT / "chroma_data",
        help="Chroma persistent directory.",
    )
    parser.add_argument(
        "--collection",
        default="powerpaleontology_chunks",
        help="Chroma collection name.",
    )
    parser.add_argument(
        "--top-k",
        type=int,
        default=8,
        help="Number of evidence chunks sent to GeoGPT.",
    )
    parser.add_argument(
        "--candidate-limit",
        type=int,
        default=20,
        help="Candidate count for each retrieval source.",
    )
    parser.add_argument(
        "--ingest",
        action="store_true",
        help="Parse and index the PDF if it is not already in Chroma.",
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
    return parser


def compute_document_id(pdf_path: Path) -> str:
    """计算真实 MinerU 对本地 PDF 使用的 document_id。"""

    digest = hashlib.sha256()
    with pdf_path.open("rb") as pdf_file:
        for block in iter(lambda: pdf_file.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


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


def ingest_document(
    pdf_path: Path,
    *,
    embedding: FakeEmbeddingAdapter | OllamaEmbeddingAdapter,
    embedding_model: str,
    store: ChromaVectorStore,
) -> list[Chunk]:
    """调用真实 MinerU 解析 PDF，并将语义分块写入 Chroma。"""

    from powerpaleontology_mineru_adapter.adapter import MinerUAdapterImpl

    with MinerUAdapterImpl.from_env() as mineru:
        document = mineru.parse_file(pdf_path)

    chunks = SemanticBlockChunker().chunk_document(document)
    if not chunks:
        raise RuntimeError("No chunks were generated from the PDF")

    vectors = embedding.embed_chunks(chunks)
    if len(vectors) != len(chunks):
        raise RuntimeError("Embedding count does not match chunk count")

    store.upsert_chunks(
        chunks=chunks,
        vectors=vectors,
        embedding_model=embedding_model,
        metadata_extra={"source_path": document.source_path},
    )
    return chunks


def build_lexical_documents(
    chunks: list[Any],
) -> list[LexicalDocument]:
    return [
        LexicalDocument(
            chunk_id=chunk.chunk_id,
            document_id=chunk.document_id,
            page_no=chunk.page_no,
            block_ids=chunk.block_ids,
            section=chunk.section,
            text=chunk.text,
            embedding_model=chunk.embedding_model,
            metadata=chunk.metadata,
        )
        for chunk in chunks
    ]


def build_report(
    *,
    pdf_path: Path,
    document_id: str,
    target_taxon: str,
    embedding_model: str,
    stored_chunk_count: int,
    extraction: TaxonExtraction,
    lexical_documents: list[LexicalDocument],
) -> dict[str, Any]:
    context_by_chunk_id = {
        document.chunk_id: document
        for document in lexical_documents
    }
    cited_chunk_ids = {
        citation.chunk_id
        for citations in extraction.evidence.values()
        for citation in citations
    }

    return {
        "pdf_path": str(pdf_path),
        "document_id": document_id,
        "target_taxon": target_taxon,
        "embedding_model": embedding_model,
        "stored_chunk_count": stored_chunk_count,
        "extraction": extraction.model_dump(mode="json"),
        "evidence_contexts": [
            {
                "chunk_id": document.chunk_id,
                "document_id": document.document_id,
                "page_no": document.page_no,
                "block_ids": list(document.block_ids),
                "section": document.section,
                "text": document.text,
                "metadata": document.metadata,
            }
            for document in lexical_documents
            if document.chunk_id in cited_chunk_ids
        ],
    }


def write_report(report: dict[str, Any], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def main() -> None:
    load_env(ROOT / ".env")
    args = build_parser().parse_args()

    pdf_path = args.pdf.expanduser().resolve()
    if not pdf_path.is_file():
        raise FileNotFoundError(f"PDF file does not exist: {pdf_path}")

    output_path = (
        args.output.expanduser().resolve()
        if args.output is not None
        else pdf_path.with_name(f"{pdf_path.stem}.extraction.json")
    )

    embedding, embedding_model = build_embedding(args.embedding)
    if args.embedding_model:
        embedding_model = args.embedding_model

    try:
        storage_config = StorageConfig(
            persist_directory=args.persist_dir.expanduser().resolve(),
            collection_name=args.collection,
            embedding_dimension=embedding.get_dimension(),
        )
        document_id = compute_document_id(pdf_path)

        with ChromaVectorStore(config=storage_config) as store:
            stored_chunks = store.get_chunks(
                where={"document_id": document_id}
            )
            if not stored_chunks and not args.ingest:
                raise RuntimeError(
                    "PDF is not indexed; rerun with --ingest"
                )
            if not stored_chunks:
                stored_chunks = ingest_document(
                    pdf_path=pdf_path,
                    embedding=embedding,
                    embedding_model=embedding_model,
                    store=store,
                )

            lexical_documents = build_lexical_documents(stored_chunks)
            semantic_retriever = SemanticRetriever(
                embedding_adapter=embedding,
                vector_store=store,
            )
            lexical_retriever = BM25LexicalRetriever(
                documents=lexical_documents,
            )
            hybrid_retriever = HybridRetriever(
                semantic_retriever=semantic_retriever,
                lexical_retriever=lexical_retriever,
                reranker=RRFReranker(),
                candidate_limit=args.candidate_limit,
            )

            request = ExtractionRequest(
                target_taxon=args.target_taxon,
                document_id=document_id,
                top_k=args.top_k,
            )

            if args.geogpt == "fake":
                adapter = FakeGeoGPTAdapter()
            else:
                config = GeoGPTConfig.from_env()
                if args.no_proxy:
                    config = replace(config, trust_env=False)
                adapter = GeoGPTHTTPAdapter(config=config)

            try:
                extraction = run_taxon_extraction(
                    request,
                    retriever=hybrid_retriever,
                    adapter=adapter,
                )
            finally:
                close = getattr(adapter, "close", None)
                if callable(close):
                    close()

        report = build_report(
            pdf_path=pdf_path,
            document_id=document_id,
            target_taxon=args.target_taxon,
            embedding_model=embedding_model,
            stored_chunk_count=len(stored_chunks),
            extraction=extraction,
            lexical_documents=lexical_documents,
        )
        write_report(report, output_path)
    finally:
        close_embedding(embedding)

    print(
        json.dumps(
            {
                "document_id": document_id,
                "target_taxon": args.target_taxon,
                "output": str(output_path),
                "scientific_name": (
                    extraction.record.scientific_name
                ),
                "non_null_fields": len(
                    extraction.evidence
                ),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
