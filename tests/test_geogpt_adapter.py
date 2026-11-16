from __future__ import annotations

import json

import pytest

from powerpaleontology_extraction import TaxonExtraction
from powerpaleontology_geogpt_adapter import (
    FakeGeoGPTAdapter,
    GeoGPTAdapter,
    GeoGPTInputError,
)


def test_fake_adapter_satisfies_geogpt_protocol():
    adapter = FakeGeoGPTAdapter()

    assert isinstance(adapter, GeoGPTAdapter)


def test_fake_adapter_returns_default_valid_json():
    adapter = FakeGeoGPTAdapter()
    prompt = "Return one JSON object only."

    response = adapter.complete(prompt)

    assert adapter.calls == [prompt]
    assert TaxonExtraction.model_validate(json.loads(response)) == TaxonExtraction(
        record={},
        evidence={},
    )


def test_fake_adapter_returns_configured_response():
    response = '{"record": {}, "evidence": {}}'
    adapter = FakeGeoGPTAdapter(response=response)
    prompt = "Return one JSON object only."

    assert adapter.complete(prompt) == response
    assert adapter.calls == [prompt]


def test_fake_adapter_rejects_empty_prompt():
    adapter = FakeGeoGPTAdapter()

    with pytest.raises(GeoGPTInputError):
        adapter.complete("   ")
