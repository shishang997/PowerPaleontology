from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.common import ensure_package_paths, load_env  # noqa: E402

ensure_package_paths()

from powerpaleontology_gemini_adapter import (  # noqa: E402
    GeminiConfig,
    GeminiFilesHTTPAdapter,
)
from scripts.llm_swap_pipeline import recognize_taxa_with_gemini_files  # noqa: E402


EXPECTED_BIVALVIA_TARGETS = [
    "Genus Solemya Lamarck, 1818",
    "Solemya sp.",
    "Genus ?Nucula Lamarck, 1799",
    "?Nucula sp.",
    "Genus ?Malletia Des Moulins, 1832",
    "?Malletia sp.",
    "Genus Neilonella Dall, 1881",
    "Neilonella sp.",
    "Genus Yoldiella Verrill and Bush, 1897",
    "Yoldiella spitsbergensis Amano sp. nov.",
    "Genus ?Mytilus Linnaeus, 1758",
    "?Mytilus hauniensis (Rosenkrantz, 1920)",
    "Genus ?Musculus Röding, 1798",
    "?Musculus sp.",
    "Genus Inoperna Conrad, 1875",
    "Inoperna plenicostata (Anderson, 1970)",
    "Genus Rhacothyas Åström and Oliver in Åström et al., 2017",
    "Rhacothyas spitzbergensis (Anderson, 1970)",
    "Genus ?Pleuromya Agassiz, 1842",
    "?Pleuromya sp.",
    "Genus ?Arctica Schumacher, 1817",
    "?Arctica sp.",
    "Genus ?Tellina Linnaeus, 1758",
    "?Tellina sp.",
    "Genus Xylophagella Meek, 1864",
    "Xylophagella littlei Hryniewicz sp. nov.",
    "Genus Cyrtodaria Reuss, 1801",
    "Cyrtodaria aff. rutupiensis (Morris, 1852)",
]

LEGACY_NON_BIVALVIA_EXPECTED = [
    "Teleostei gen. et sp. indet.",
]


def _load_chunks(path: Path) -> tuple[str, str, list[dict[str, Any]]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"chunks JSON must be an object: {path}")

    chunk_items = payload.get("chunk_items")
    if not isinstance(chunk_items, list) or not chunk_items:
        raise ValueError(f"chunks JSON has no chunk_items: {path}")

    document_id = ""
    for item in chunk_items:
        if not isinstance(item, Mapping):
            continue
        chunk_id = item.get("chunk_id")
        if isinstance(chunk_id, str) and "-chunk-" in chunk_id:
            document_id = chunk_id.split("-chunk-", 1)[0]
            break
    if not document_id:
        raise ValueError("cannot derive document_id from chunk_items")
    return document_id, "data/6.pdf", chunk_items


def _build_summary(
    recognition: Any,
    chunk_items: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    unique_outputs = list(
        dict.fromkeys(
            target.verbatim_name for target in recognition.targets
        ),
    )
    unique_output_set = set(unique_outputs)
    expected_set = set(EXPECTED_BIVALVIA_TARGETS)
    matched_expected = sorted(expected_set & unique_output_set)
    missed_expected = sorted(expected_set - unique_output_set)
    false_positives = sorted(unique_output_set - expected_set)

    all_chunk_text = "\n".join(
        item.get("text", "") for item in chunk_items
        if isinstance(item, Mapping)
    )
    located_outputs = sorted(
        name for name in unique_outputs if name in all_chunk_text
    )
    matched_outputs = sorted(
        name for name in unique_outputs
        if name in expected_set and name in all_chunk_text
    )

    def rate(numerator: int, denominator: int) -> float:
        return numerator / denominator if denominator else 0.0

    return {
        "expected_target_count": len(EXPECTED_BIVALVIA_TARGETS),
        "unique_output_count": len(unique_outputs),
        "verbatim_name_located_count": len(located_outputs),
        "matched_expected_count": len(matched_expected),
        "matched_output_count": len(matched_outputs),
        "verbatim_name_hit_rate": rate(
            len(located_outputs),
            len(unique_outputs),
        ),
        "coverage_rate": rate(
            len(matched_expected),
            len(EXPECTED_BIVALVIA_TARGETS),
        ),
        "accuracy_rate": rate(
            len(matched_outputs),
            len(unique_outputs),
        ),
        "targets": [target.verbatim_name for target in recognition.targets],
        "scientific_names": [
            target.scientific_name for target in recognition.targets
        ],
        "matched_expected": matched_expected,
        "missed_expected": missed_expected,
        "false_positives": false_positives,
        "warnings": [warning.model_dump() for warning in recognition.warnings],
    }


def run_gemini_metrics(
    *,
    debug_dir: Path,
    source_path: str,
) -> dict[str, Any]:
    load_env(ROOT / ".env")
    chunks_json_path = debug_dir / "03_build_chunks.json"
    document_id, default_source_path, chunk_items = _load_chunks(
        chunks_json_path,
    )
    if source_path:
        default_source_path = source_path

    with GeminiFilesHTTPAdapter(config=GeminiConfig.from_env()) as adapter:
        recognition = recognize_taxa_with_gemini_files(
            document_id=document_id,
            source_path=default_source_path,
            chunk_items=chunk_items,
            chunks_json_path=chunks_json_path,
            gemini_adapter=adapter,
        )

    summary = _build_summary(recognition, chunk_items)
    return {
        "debug_dir": str(debug_dir),
        "document_id": document_id,
        "source_path": default_source_path,
        "legacy_non_bivalvia_expected": LEGACY_NON_BIVALVIA_EXPECTED,
        **summary,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run Gemini Files target recognition on existing 6.pdf debug "
            "chunks and report verbatim-name metrics."
        ),
    )
    parser.add_argument(
        "--debug-dir",
        type=Path,
        default=ROOT / "data" / "output" / "debug",
        help="Directory containing 03_build_chunks.json.",
    )
    parser.add_argument(
        "--source-path",
        default="data/6.pdf",
        help="Source path recorded in TaxonRecognition.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "data" / "output" / "gemini_file_target_metrics.json",
        help="JSON result output path.",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    result = run_gemini_metrics(
        debug_dir=args.debug_dir,
        source_path=args.source_path,
    )
    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
