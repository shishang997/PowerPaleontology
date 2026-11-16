from __future__ import annotations

import httpx
import pytest

from powerpaleontology_core import Chunk
from powerpaleontology_embedding_adapter import (
    EmbeddingAdapter,
    EmbeddingConfig,
    OllamaEmbeddingAdapter,
    OpenAICompatibleEmbeddingAdapter,
)


def make_chunk(chunk_id: str, text: str) -> Chunk:
    """构造用于 HTTP 适配器测试的 Chunk。"""

    return Chunk(
        chunk_id=chunk_id,
        document_id="doc-0001",
        page_no=1,
        block_ids=[f"block-{chunk_id}"],
        text=text,
    )


def test_ollama_adapter_satisfies_protocol_and_embeds_batch():
    """Ollama 适配器应该调用批量接口并保持输入顺序。"""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/embed"
        payload = httpx.Request(
            method=request.method,
            url=request.url,
            content=request.content,
            headers=request.headers,
        )
        assert b"all-minilm:l6-v2" in payload.content
        assert b"first" in payload.content
        assert b"second" in payload.content

        return httpx.Response(
            200,
            json={
                "embeddings": [
                    [1.0, 0.0],
                    [0.0, 2.0],
                ]
            },
        )

    config = EmbeddingConfig(model_name="all-minilm:l6-v2")
    adapter = OllamaEmbeddingAdapter(
        config=config,
        transport=httpx.MockTransport(handler),
    )

    with adapter:
        vectors = adapter.embed_texts(["first", "second"])

    assert isinstance(adapter, EmbeddingAdapter)
    assert vectors == [[1.0, 0.0], [0.0, 1.0]]
    assert adapter.get_dimension() == 2


def test_openai_compatible_adapter_orders_remote_embeddings():
    """远程适配器应该按 index 还原远程服务返回的向量顺序。"""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/embeddings"
        assert request.headers.get("Authorization") == "Bearer test-key"

        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 1, "embedding": [0.0, 2.0]},
                    {"index": 0, "embedding": [1.0, 0.0]},
                ]
            },
        )

    config = EmbeddingConfig(
        model_name="test-embedding",
        base_url="https://embedding.example.com/v1",
        api_key="test-key",
    )
    adapter = OpenAICompatibleEmbeddingAdapter(
        config=config,
        transport=httpx.MockTransport(handler),
    )

    with adapter:
        vectors = adapter.embed_texts(["first", "second"])

    assert vectors == [[1.0, 0.0], [0.0, 1.0]]
    assert adapter.get_dimension() == 2


def test_ollama_adapter_rejects_empty_text():
    """空文本不应该发送到 Ollama。"""

    config = EmbeddingConfig(model_name="all-minilm:l6-v2")
    adapter = OllamaEmbeddingAdapter(config=config)

    with pytest.raises(Exception, match="must not be empty"):
        adapter.embed_texts(["   "])
