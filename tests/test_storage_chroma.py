"""
离线验证：`python scripts/run_pdf_to_chroma.py --adapter fake --embedding fake`
真实解析：`python scripts/run_pdf_to_chroma.py --adapter mineru --embedding fake`
真实解析 + Ollama：`python scripts/run_pdf_to_chroma.py --adapter mineru --embedding ollama`
"""

from __future__ import annotations

from pathlib import Path

import pytest
from powerpaleontology_chunking import SemanticBlockChunker
from powerpaleontology_core import Chunk
from powerpaleontology_embedding_adapter import FakeEmbeddingAdapter
from powerpaleontology_mineru_adapter.fake import FakeMinerUAdapter
from powerpaleontology_storage import (
    ChromaVectorStore,
    FakeVectorStore,
    StorageConfig,
    VectorDimensionMismatchError,
    VectorStore,
)


def _make_document(tmp_path: Path):
    adapter = FakeMinerUAdapter()
    return adapter.parse_file(tmp_path / "sample.pdf")


def test_fake_vector_store_satisfies_protocol():
    assert isinstance(FakeVectorStore(), VectorStore)


def test_fake_pipeline_upserts_and_searches_chroma(tmp_path: Path):
    document = _make_document(tmp_path)
    chunks = SemanticBlockChunker().chunk_document(document)
    assert chunks

    embedding = FakeEmbeddingAdapter(dimension=384)
    vectors = embedding.embed_chunks(chunks)
    assert len(vectors) == len(chunks)

    store = ChromaVectorStore(
        config=StorageConfig(
            persist_directory=tmp_path / "chroma",
            collection_name="test_chunks",
            embedding_dimension=384,
        )
    )
    with store:
        stored_ids = store.upsert_chunks(
            chunks=chunks,
            vectors=vectors,
            embedding_model="fake-all-minilm",
        )
        assert stored_ids == [chunk.chunk_id for chunk in chunks]
        assert store.count() == len(chunks)

        results = store.search(
            query_vector=vectors[0],
            limit=3,
            where={"document_id": document.document_id},
        )
        assert results
        assert results[0].chunk_id == chunks[0].chunk_id
        assert results[0].document_id == document.document_id
        assert results[0].text == chunks[0].text
        assert results[0].embedding_model == "fake-all-minilm"

        store.delete_document(document.document_id)
        assert store.count() == 0


def test_chroma_rejects_wrong_vector_dimension(tmp_path: Path):
    chunk = Chunk(
        chunk_id="chunk-1",
        document_id="doc-1",
        page_no=1,
        block_ids=["block-1"],
        text="A palaeontological specimen.",
    )
    store = ChromaVectorStore(
        config=StorageConfig(
            persist_directory=tmp_path / "chroma",
            collection_name="dimension_test",
            embedding_dimension=2,
        )
    )
    with store:
        store.upsert_chunks(
            chunks=[chunk],
            vectors=[[1.0, 0.0]],
            embedding_model="fake",
        )
        with pytest.raises(VectorDimensionMismatchError):
            store.upsert_chunks(
                chunks=[chunk],
                vectors=[[1.0, 0.0, 0.0]],
                embedding_model="fake",
            )
