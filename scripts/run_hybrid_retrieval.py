from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from powerpaleontology_embedding_adapter import (
    EmbeddingConfig,
    FakeEmbeddingAdapter,
    OllamaEmbeddingAdapter,
)
from powerpaleontology_retrieval import (
    BM25LexicalRetriever,
    HybridRetriever,
    LexicalDocument,
    RetrievalRequest,
    RRFReranker,
    SemanticRetriever,
)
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
        description="Run hybrid retrieval over the PowerPaleontology Chroma collection."
    )
    parser.add_argument(
        "--query",
        required=True,
        help="Natural-language query.",
    )
    parser.add_argument(
        "--embedding",
        choices=["fake", "ollama"],
        default="fake",
        help="Use the deterministic fake embedding or local Ollama.",
    )
    parser.add_argument(
        "--embedding-model",
        default=None,
        help="Override the embedding model name written into the report.",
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
        "--limit",
        type=int,
        default=10,
        help="Maximum number of chunks to return.",
    )
    parser.add_argument(
        "--candidate-limit",
        type=int,
        default=20,
        help="How many candidates each source should retrieve before reranking.",
    )
    parser.add_argument(
        "--document-id",
        default=None,
        help="Optional document_id filter.",
    )
    parser.add_argument(
        "--section",
        default=None,
        help="Optional exact section filter.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Write the hybrid retrieval report to this JSON file.",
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


def build_where(args: argparse.Namespace) -> dict[str, Any] | None:
    conditions: list[dict[str, Any]] = []
    if args.document_id:
        conditions.append({"document_id": args.document_id})
    if args.section:
        conditions.append({"section": args.section})

    if not conditions:
        return None
    if len(conditions) == 1:
        return conditions[0]
    return {"$and": conditions}


def main() -> None:
    load_env(ROOT / ".env")
    args = build_parser().parse_args()

    embedding, embedding_model = build_embedding(args.embedding)
    if args.embedding_model:
        embedding_model = args.embedding_model

    try:
        embedding_dimension = embedding.get_dimension()
        storage_config = StorageConfig(
            persist_directory=args.persist_dir.expanduser().resolve(),
            collection_name=args.collection,
            embedding_dimension=embedding_dimension,
        )

        where_filter = build_where(args)
        store = ChromaVectorStore(config=storage_config)
        vector_count = store.count()
        stored_chunks = store.get_chunks(where=where_filter)

        lexical_documents = [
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
            for chunk in stored_chunks
        ]

        semantic_retriever = SemanticRetriever(
            embedding_adapter=embedding,
            vector_store=store,
        )
        lexical_retriever = BM25LexicalRetriever(documents=lexical_documents)
        hybrid_retriever = HybridRetriever(
            semantic_retriever=semantic_retriever,
            lexical_retriever=lexical_retriever,
            reranker=RRFReranker(),
            candidate_limit=args.candidate_limit,
        )
        results = hybrid_retriever.retrieve(
            RetrievalRequest(
                query=args.query,
                limit=args.limit,
                where=where_filter,
            )
        )
    finally:
        close_embedding(embedding)

    report: dict[str, Any] = {
        "query": args.query,
        "persist_directory": str(storage_config.persist_directory),
        "collection": storage_config.collection_name,
        "vector_count": vector_count,
        "lexical_document_count": len(lexical_documents),
        "candidate_limit": args.candidate_limit,
        "embedding_model": embedding_model,
        "embedding_dimension": embedding_dimension,
        "result_count": len(results),
        "results": [
            {
                "rank": index + 1,
                "chunk_id": result.chunk_id,
                "document_id": result.document_id,
                "page_no": result.page_no,
                "section": result.section,
                "block_ids": list(result.block_ids),
                "score": result.score,
                "distance": result.distance,
                "text": result.text,
                "metadata": result.metadata,
            }
            for index, result in enumerate(results)
        ],
    }

    if args.output:
        output_path = args.output.expanduser().resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.output:
        print(f"Report written to: {output_path}")


if __name__ == "__main__":
    main()
