from __future__ import annotations

import importlib.util
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from powerpaleontology_extraction import build_taxon_extraction_prompt
from powerpaleontology_geogpt_adapter import FakeGeoGPTAdapter


ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "scripts" / "run_full_document_extraction.py"


def _script_module():
    spec = importlib.util.spec_from_file_location(
        "run_full_document_extraction",
        SCRIPT_PATH,
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _discovery_payload() -> dict:
    return {
        "document_id": "doc-1",
        "unique_taxa": [
            {
                "document_id": "doc-1",
                "normalized_name": "Claraia aurita",
                "raw_name": "Claraia aurita",
                "taxon_level": "species",
                "evidence": [],
            },
            {
                "document_id": "doc-1",
                "normalized_name": "Claraia",
                "raw_name": "Claraia",
                "taxon_level": "genus",
                "evidence": [],
            },
        ],
    }


def _evidence_unit() -> dict:
    return {
        "unit_id": "unit-chunk-1",
        "document_id": "doc-1",
        "chunk_id": "chunk-1",
        "block_ids": ["block-1"],
        "paragraph_id": "chunk-1-paragraph-0001",
        "page_no": 1,
        "section": "Diagnosis",
        "sentence_id": "unit-chunk-1",
        "text": "Claraia aurita has an ovate shell.",
        "char_start": 0,
        "char_end": 34,
        "role": "direct",
        "target_mention_ids": [],
        "mention_ids": [],
        "other_taxon_names": [],
    }


def _response() -> str:
    return json.dumps(
        {
            "record": {
                "scientific_name": "Claraia aurita",
                "taxon_level": "species",
            },
            "evidence": {
                "record.scientific_name": [
                    {
                        "chunk_id": "chunk-1",
                        "unit_id": "unit-chunk-1",
                        "sentence_id": "unit-chunk-1",
                        "quote": "Claraia aurita has an ovate shell.",
                    }
                ],
                "record.taxon_level": [
                    {
                        "chunk_id": "chunk-1",
                        "unit_id": "unit-chunk-1",
                        "sentence_id": "unit-chunk-1",
                        "quote": "Claraia aurita has an ovate shell.",
                    }
                ],
            },
        },
        ensure_ascii=False,
    )


def test_checkpoint_fingerprint_changes_with_input_and_taxa(tmp_path: Path):
    module = _script_module()
    discovery = tmp_path / "discovered.json"
    discovery.write_text(
        json.dumps(_discovery_payload(), ensure_ascii=False),
        encoding="utf-8",
    )
    args = module.build_parser().parse_args(
        ["--embedding", "fake", "--geogpt", "fake", "--concurrency", "2"]
    )
    selected = module.select_target_taxa(
        json.loads(discovery.read_text(encoding="utf-8")),
        allowed_levels={"genus", "species"},
    )[0]

    first = module.checkpoint_fingerprint(
        args,
        discovered_path=discovery,
        selected_taxa=selected,
    )
    second = module.checkpoint_fingerprint(
        args,
        discovered_path=discovery,
        selected_taxa=selected[:1],
    )

    discovery.write_text(
        json.dumps({**_discovery_payload(), "new_field": True}, ensure_ascii=False),
        encoding="utf-8",
    )
    third = module.checkpoint_fingerprint(
        args,
        discovered_path=discovery,
        selected_taxa=selected,
    )

    assert first != second
    assert first != third


def test_checkpoint_round_trip_and_raw_response_cache(tmp_path: Path):
    module = _script_module()
    checkpoint_path = tmp_path / "checkpoint.json"
    fingerprint = "fingerprint"
    results = {"0001|doc-1|Claraia|genus": {"status": "success"}}
    cache = {
        "prompt-a": {"geogpt": "fake", "raw_response": "{}"},
        "prompt-b": {"geogpt": "real", "raw_response": "{}"},
        "prompt-c": {"geogpt": "fake"},
    }
    review = [{"target_taxon": "Claraia", "reason": "low_confidence_attribution"}]

    module.write_checkpoint(
        checkpoint_path,
        fingerprint=fingerprint,
        results=results,
        raw_response_cache=cache,
        human_review_results=review,
    )

    loaded = module.load_checkpoint(checkpoint_path, fingerprint)
    assert loaded is not None
    assert loaded["completed_results"] == results
    assert loaded["human_review_results"] == review
    assert module.raw_response_cache_from_checkpoint(
        loaded,
        geogpt="fake",
    ) == {"prompt-a": cache["prompt-a"]}
    assert module.load_checkpoint(checkpoint_path, "different") is None


def test_run_extraction_job_uses_prompt_hash_cache():
    module = _script_module()
    unit = module.parse_evidence_units([_evidence_unit()])[0]
    prompt = build_taxon_extraction_prompt(
        "Claraia aurita",
        "doc-1",
        evidence_units=[unit],
    )
    prompt_hash = module._sha256_json(prompt)
    job = module.ExtractionJob(
        key="0001|doc-1|Claraia aurita|species",
        taxon={"document_id": "doc-1", "normalized_name": "Claraia aurita"},
        document_id="doc-1",
        prompt=prompt,
        prompt_hash=prompt_hash,
        evidence_units=[unit],
        evidence_pack={"target_taxon": "Claraia aurita"},
    )
    adapter = FakeGeoGPTAdapter(response=_response())

    key, result, raw_response, review = module.run_extraction_job(
        job,
        adapter=adapter,
        raw_response_cache={
            prompt_hash: {"geogpt": "fake", "raw_response": _response()},
        },
        geogpt="fake",
    )

    assert key == job.key
    assert adapter.calls == []
    assert raw_response is None
    assert review == []
    assert result["status"] == "success"
    assert result["response_cache_status"] == "hit"
    assert result["prompt_hash"] == prompt_hash
    assert result["evidence_pack"] == job.evidence_pack


def test_job_keys_preserve_discovery_order():
    module = _script_module()
    taxon = {
        "document_id": "doc-1",
        "normalized_name": "Claraia aurita",
        "taxon_level": "species",
    }

    assert module.taxon_job_key(
        "doc-1",
        taxon,
        sequence=12,
    ) == "0012|doc-1|Claraia aurita|species"


def test_extract_jobs_run_concurrently():
    module = _script_module()
    unit = module.parse_evidence_units([_evidence_unit()])[0]
    jobs = []
    for sequence in ("0001", "0002"):
        prompt = build_taxon_extraction_prompt(
            "Claraia aurita",
            "doc-1",
            evidence_units=[unit],
        )
        jobs.append(
            module.ExtractionJob(
                key=f"{sequence}|doc-1|Claraia aurita|species",
                taxon={
                    "document_id": "doc-1",
                    "normalized_name": "Claraia aurita",
                },
                document_id="doc-1",
                prompt=prompt,
                prompt_hash=module._sha256_json(prompt),
                evidence_units=[unit],
                evidence_pack={"target_taxon": "Claraia aurita"},
            )
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(
                module.run_extraction_job,
                job,
                adapter=FakeGeoGPTAdapter(response=_response()),
                raw_response_cache={},
                geogpt="fake",
            )
            for job in jobs
        ]
        results = [future.result()[0] for future in futures]

    assert results == [job.key for job in jobs]
