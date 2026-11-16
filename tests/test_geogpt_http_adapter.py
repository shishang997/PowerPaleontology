from __future__ import annotations

import json

import httpx
import pytest

from powerpaleontology_geogpt_adapter import (
    GeoGPTAdapter,
    GeoGPTConfig,
    GeoGPTHTTPAdapter,
)


def _config(**overrides: str) -> GeoGPTConfig:
    values: dict[str, str] = {
        "base_url": "https://geogpt.zero2x.org.cn",
        "api_key": "test-token",
    }
    values.update(overrides)
    return GeoGPTConfig(**values)


def _sse_chunk(content: str) -> bytes:
    payload = {
        "choices": [
            {"delta": {"content": content}, "index": 0}
        ],
        "object": "chat.completion.chunk",
    }
    encoded = json.dumps(json.dumps(payload, ensure_ascii=False))
    return f"data:{encoded}\n\n".encode("utf-8")


def test_http_adapter_creates_session_and_consumes_sse():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == "Bearer test-token"
        if request.url.path == "/be-api/service/api/geoChat/generate":
            return httpx.Response(
                200,
                json={"code": "00000", "data": "session-1"},
            )

        assert request.url.path == "/be-api/service/api/geoChat/sendMsg"
        assert b"session-1" in request.content
        assert b"Qwen2.5-72B-GeoGPT" in request.content
        return httpx.Response(
            200,
            content=(
                    _sse_chunk('{"record": {}, "evidence": {}}')
                + b'data:"[DONE]"\n\n'
            ),
        )

    adapter = GeoGPTHTTPAdapter(
        config=_config(),
        transport=httpx.MockTransport(handler),
    )

    with adapter:
        response = adapter.complete("Return one JSON object only.")

    assert isinstance(adapter, GeoGPTAdapter)
    assert response == '{"record": {}, "evidence": {}}'


def test_http_adapter_rejects_api_error():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("generate"):
            return httpx.Response(401, text="unauthorized")
        return httpx.Response(200)

    adapter = GeoGPTHTTPAdapter(
        config=_config(),
        transport=httpx.MockTransport(handler),
    )

    with adapter, pytest.raises(Exception, match="status 401"):
        adapter.complete("Return JSON.")
