from __future__ import annotations

from pathlib import Path

from powerpaleontology_chunking import SemanticBlockChunker
from powerpaleontology_embedding_adapter import FakeEmbeddingAdapter
from powerpaleontology_mineru_adapter.fake import FakeMinerUAdapter
from powerpaleontology_retrieval import (
    RetrievalRequest,
    Retriever,
    SemanticRetriever,
)
from powerpaleontology_storage import (
    ChromaVectorStore,
    FakeVectorStore,
    StorageConfig,
)


def _build_chunked_document(tmp_path: Path):
    document = FakeMinerUAdapter().parse_file(tmp_path / "sample.pdf")
    chunks = SemanticBlockChunker().chunk_document(document)
    return document, chunks


def test_semantic_retriever_satisfies_protocol():
    retriever = SemanticRetriever(
        embedding_adapter=FakeEmbeddingAdapter(dimension=384),
        vector_store=FakeVectorStore(),
    )
    assert isinstance(retriever, Retriever)


def test_semantic_retriever_with_fake_vector_store(tmp_path: Path):
    _, chunks = _build_chunked_document(tmp_path)
    embedding = FakeEmbeddingAdapter(dimension=384)
    vectors = embedding.embed_chunks(chunks)

    store = FakeVectorStore()
    store.upsert_chunks(
        chunks=chunks,
        vectors=vectors,
        embedding_model="fake-all-minilm",
    )

    retriever = SemanticRetriever(
        embedding_adapter=embedding,
        vector_store=store,
    )
    results = retriever.retrieve(
        RetrievalRequest(
            query=chunks[0].text,
            limit=2,
            where={"document_id": chunks[0].document_id},
        )
    )

    assert len(results) == 2
    assert results[0].chunk_id == chunks[0].chunk_id
    assert results[0].text == chunks[0].text
    assert results[0].embedding_model == "fake-all-minilm"


def test_semantic_retriever_with_chroma(tmp_path: Path):
    document, chunks = _build_chunked_document(tmp_path)
    embedding = FakeEmbeddingAdapter(dimension=384)
    vectors = embedding.embed_chunks(chunks)

    store = ChromaVectorStore(
        config=StorageConfig(
            persist_directory=tmp_path / "chroma",
            collection_name="retrieval_test",
            embedding_dimension=384,
        )
    )
    with store:
        store.upsert_chunks(
            chunks=chunks,
            vectors=vectors,
            embedding_model="fake-all-minilm",
        )

        retriever = SemanticRetriever(
            embedding_adapter=embedding,
            vector_store=store,
        )
        results = retriever.retrieve(
            RetrievalRequest(
                query=chunks[0].text,
                limit=3,
                where={"document_id": document.document_id},
            )
        )

    assert results
    assert results[0].chunk_id == chunks[0].chunk_id
    assert results[0].document_id == document.document_id
    assert results[0].text == chunks[0].text
