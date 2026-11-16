from __future__ import annotations

import math

import pytest

from powerpaleontology_core import Chunk
from powerpaleontology_embedding_adapter import (
    EmbeddingAdapter,
    EmbeddingConfig,
    EmbeddingInputError,
    FakeEmbeddingAdapter,
)


def make_chunk(chunk_id: str, text: str) -> Chunk:
    """构造一个用于单元测试的 Chunk。"""

    return Chunk(
        chunk_id=chunk_id,
        document_id="doc-0001",
        page_no=1,
        block_ids=[f"block-{chunk_id}"],
        text=text,
    )


def test_fake_adapter_satisfies_embedding_adapter_protocol():
    """假适配器应该满足 EmbeddingAdapter 接口。"""

    adapter = FakeEmbeddingAdapter()
    assert isinstance(adapter, EmbeddingAdapter)


def test_fake_adapter_returns_configured_dimension():
    """假适配器应该返回配置的向量维度。"""

    adapter = FakeEmbeddingAdapter(dimension=16)
    assert adapter.get_dimension() == 16
    assert len(adapter.embed_texts(["hello"])[0]) == 16


def test_fake_adapter_is_deterministic_and_normalized():
    """相同文本应该产生相同向量，并且默认归一化。"""

    adapter = FakeEmbeddingAdapter(dimension=16)
    first_vector = adapter.embed_texts(["same text"])[0]
    second_vector = adapter.embed_texts(["same text"])[0]

    assert first_vector == second_vector
    assert math.isclose(sum(value * value for value in first_vector), 1.0)


def test_fake_adapter_embeds_chunks_in_input_order():
    """Chunk 列表应该按输入顺序生成向量。"""

    adapter = FakeEmbeddingAdapter(dimension=8)
    chunks = [
        make_chunk("chunk-1", "first chunk"),
        make_chunk("chunk-2", "second chunk"),
    ]

    vectors = adapter.embed_chunks(chunks)
    expected_vectors = adapter.embed_texts([chunk.text for chunk in chunks])

    assert vectors == expected_vectors


def test_fake_adapter_rejects_empty_text():
    """空文本不应该进入 Embedding 流程。"""

    adapter = FakeEmbeddingAdapter(dimension=8)

    with pytest.raises(EmbeddingInputError):
        adapter.embed_texts(["   "])


def test_embedding_config_from_env(monkeypatch):
    """环境变量应该能够覆盖默认配置。"""

    monkeypatch.setenv("EMBEDDING_MODEL_NAME", "test-model")
    monkeypatch.setenv("EMBEDDING_DEVICE", "cpu")
    monkeypatch.setenv("EMBEDDING_BATCH_SIZE", "8")
    monkeypatch.setenv("EMBEDDING_NORMALIZE_EMBEDDINGS", "false")
    monkeypatch.setenv("EMBEDDING_MAX_INPUT_CHARACTERS", "1000")

    config = EmbeddingConfig.from_env()

    assert config.model_name == "test-model"
    assert config.device == "cpu"
    assert config.batch_size == 8
    assert config.normalize_embeddings is False
    assert config.max_input_characters == 1000
