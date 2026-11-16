from __future__ import annotations

from pathlib import Path

from powerpaleontology_chunking import SemanticBlockChunker
from powerpaleontology_embedding_adapter import FakeEmbeddingAdapter
from powerpaleontology_mineru_adapter.fake import FakeMinerUAdapter
from powerpaleontology_retrieval import (
    BM25LexicalRetriever,
    HybridRetriever,
    LexicalDocument,
    RetrievalRequest,
    RetrievalResult,
    RRFReranker,
    SemanticRetriever,
)
from powerpaleontology_storage import (
    ChromaVectorStore,
    FakeVectorStore,
    StorageConfig,
)


def _make_lexical_documents() -> list[LexicalDocument]:
    metadata = {"document_id": "doc-1", "page_no": 1}
    return [
        LexicalDocument(
            chunk_id="chunk-1",
            document_id="doc-1",
            page_no=1,
            block_ids=("block-1",),
            section="Description",
            text="A large theropod dinosaur specimen from the Lower Cretaceous.",
            embedding_model="fake-all-minilm",
            metadata=dict(metadata),
        ),
        LexicalDocument(
            chunk_id="chunk-2",
            document_id="doc-1",
            page_no=1,
            block_ids=("block-2",),
            section="Stratigraphy",
            text="An ammonite assemblage was used for biostratigraphic correlation.",
            embedding_model="fake-all-minilm",
            metadata=dict(metadata),
        ),
    ]


def _make_candidate(
    chunk_id: str,
    *,
    score: float,
) -> RetrievalResult:
    return RetrievalResult(
        chunk_id=chunk_id,
        document_id="doc-1",
        page_no=1,
        block_ids=(f"block-{chunk_id}",),
        section=None,
        text=f"text {chunk_id}",
        score=score,
        distance=1.0 - score,
        embedding_model="fake-all-minilm",
        metadata={"chunk_id": chunk_id},
    )


def test_bm25_lexical_retriever_ranks_relevant_chunks():
    documents = _make_lexical_documents()
    retriever = BM25LexicalRetriever(documents=documents)

    results = retriever.retrieve(
        RetrievalRequest(query="theropod dinosaur specimen", limit=2)
    )

    assert results
    assert results[0].chunk_id == "chunk-1"
    assert results[0].score > 0
    assert all(result.distance == 0.0 for result in results)


def test_rrf_reranker_prefers_multi_source_hits():
    semantic_candidates = [
        _make_candidate("chunk-1", score=0.95),
        _make_candidate("chunk-2", score=0.80),
        _make_candidate("chunk-3", score=0.70),
    ]
    lexical_candidates = [
        _make_candidate("chunk-2", score=1.0),
        _make_candidate("chunk-4", score=0.90),
    ]

    reranker = RRFReranker(k=60)
    reranked = reranker.rerank(
        request=RetrievalRequest(query="query", limit=3),
        candidates_by_source={
            "semantic": semantic_candidates,
            "lexical": lexical_candidates,
        },
    )

    assert reranked[0].chunk_id == "chunk-2"
    assert len(reranked) == 3
    assert reranked[1].chunk_id == "chunk-1"
    assert reranked[2].chunk_id == "chunk-4"


def test_hybrid_retriever_combines_semantic_and_lexical(tmp_path: Path):
    document = FakeMinerUAdapter().parse_file(tmp_path / "sample.pdf")
    chunks = SemanticBlockChunker().chunk_document(document)
    embedding = FakeEmbeddingAdapter(dimension=384)
    vectors = embedding.embed_chunks(chunks)

    store = FakeVectorStore()
    store.upsert_chunks(
        chunks=chunks,
        vectors=vectors,
        embedding_model="fake-all-minilm",
    )
    lexical_documents = [
        LexicalDocument(
            chunk_id=chunk.chunk_id,
            document_id=chunk.document_id,
            page_no=chunk.page_no,
            block_ids=chunk.block_ids,
            section=chunk.section,
            text=chunk.text,
            embedding_model="fake-all-minilm",
            metadata={"document_id": chunk.document_id},
        )
        for chunk in chunks
    ]

    retriever = HybridRetriever(
        semantic_retriever=SemanticRetriever(
            embedding_adapter=embedding,
            vector_store=store,
        ),
        lexical_retriever=BM25LexicalRetriever(documents=lexical_documents),
        reranker=RRFReranker(),
        candidate_limit=10,
    )

    results = retriever.retrieve(
        RetrievalRequest(
            query=chunks[0].text,
            limit=3,
            where={"document_id": document.document_id},
        )
    )

    assert results
    assert all(result.document_id == document.document_id for result in results)
    assert results[0].chunk_id in {chunk.chunk_id for chunk in chunks}


def test_chroma_get_chunks_supports_bm25_index(tmp_path: Path):
    document = FakeMinerUAdapter().parse_file(tmp_path / "sample.pdf")
    chunks = SemanticBlockChunker().chunk_document(document)
    embedding = FakeEmbeddingAdapter(dimension=384)
    vectors = embedding.embed_chunks(chunks)

    store = ChromaVectorStore(
        config=StorageConfig(
            persist_directory=tmp_path / "chroma",
            collection_name="hybrid_retrieval_test",
            embedding_dimension=384,
        )
    )
    with store:
        store.upsert_chunks(
            chunks=chunks,
            vectors=vectors,
            embedding_model="fake-all-minilm",
        )
        stored_chunks = store.get_chunks(
            where={"document_id": document.document_id}
        )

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
    lexical_retriever = BM25LexicalRetriever(documents=lexical_documents)
    results = lexical_retriever.retrieve(
        RetrievalRequest(query=chunks[0].text, limit=1)
    )

    assert results
    assert results[0].chunk_id == chunks[0].chunk_id
