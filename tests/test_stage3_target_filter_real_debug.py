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

from powerpaleontology_geogpt_adapter import (  # noqa: E402
    GeoGPTConfig,
    GeoGPTHTTPAdapter,
)
from scripts.recognize_taxa import recognize_taxa  # noqa: E402


EXPECTED_TARGETS = [
    "Genus Neoliothyrina Sahni, 1925",
    "Neoliothyrina nakremi Bitner sp. nov.",
    "Genus Aporrhais Costa, 1778",
    "Aporrhais cf. gracilis Koenen, 1885",
    "Genus Globularia Swainson, 1840",
    "Globularia isfjordensis (Vonderbank, 1970)",
    "Ellipsoscapha Stephenson, 1941",
    "Ellipsoscapha sp.",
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
    "Genus ?Capitulum Gray, 1825",
    "?Capitulum lailae (Gripp, 1927)",
    "Genus Protomunida Beurlen, 1930",
    "Protomunida spitzbergica (Gripp, 1927)",
    "Genus Valamunida Klompmaker and Robins nov.",
    "Valamunida haeggi Klompmaker and Robins sp. nov.",
    "Teleostei gen. et sp. indet.",
]


def _load_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"expected JSON object in {path}")
    return payload


def _document_id(chunk_items: Sequence[Mapping[str, Any]]) -> str:
    for item in chunk_items:
        chunk_id = item.get("chunk_id")
        if isinstance(chunk_id, str) and "-chunk-" in chunk_id:
            return chunk_id.split("-chunk-", 1)[0]
    raise ValueError("cannot derive document_id from chunk_items")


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
    expected_set = set(EXPECTED_TARGETS)
    matched_expected = sorted(expected_set & unique_output_set)
    missed_expected = sorted(expected_set - unique_output_set)
    false_positives = sorted(unique_output_set - expected_set)

    all_chunk_text = "\n".join(
        item.get("text", "") for item in chunk_items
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

    stage3_rejected = [
        warning.message
        for warning in recognition.warnings
        if warning.code == "stage3_rejected_not_target"
    ]

    return {
        "expected_target_count": len(EXPECTED_TARGETS),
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
            len(EXPECTED_TARGETS),
        ),
        "accuracy_rate": rate(
            len(matched_outputs),
            len(unique_outputs),
        ),
        "stage3_rejected_count": len(stage3_rejected),
        "targets": [target.verbatim_name for target in recognition.targets],
        "matched_expected": matched_expected,
        "missed_expected": missed_expected,
        "false_positives": false_positives,
        "stage3_rejected": stage3_rejected,
        "warnings": [warning.model_dump() for warning in recognition.warnings],
    }


def run_real_debug(
    *,
    debug_dir: Path,
    source_path: str,
    run_stage1: bool,
) -> dict[str, Any]:
    load_env(ROOT / ".env")
    chunks_payload = _load_json(debug_dir / "03_build_chunks.json")
    chunk_items = chunks_payload.get("chunk_items")
    if not isinstance(chunk_items, list) or not chunk_items:
        raise ValueError("03_build_chunks.json has no chunk_items")

    classifications: dict[str, str] | None = None
    if not run_stage1:
        stage1_payload = _load_json(
            debug_dir / "04_stage1_classifications.json",
        )
        raw_classifications = stage1_payload.get("classifications")
        if not isinstance(raw_classifications, dict):
            raise ValueError("04_stage1_classifications.json has no classifications")
        classifications = {
            str(key): value
            for key, value in raw_classifications.items()
            if value in {"formal_treatment", "not_formal_treatment"}
        }

    document_id = _document_id(chunk_items)
    with GeoGPTHTTPAdapter(config=GeoGPTConfig.from_env()) as adapter:
        recognition = recognize_taxa(
            document_id=document_id,
            source_path=source_path,
            chunk_items=chunk_items,
            geogpt_adapter=adapter,
            classifications=classifications,
        )

    summary = _build_summary(recognition, chunk_items)
    return {
        "debug_dir": str(debug_dir),
        "document_id": document_id,
        "source_path": source_path,
        "stage1_reused": not run_stage1,
        **summary,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run Stage 2 + Stage 3 on existing 6.pdf debug chunks and "
            "report target-name metrics."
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
        "--run-stage1",
        action="store_true",
        help="Run Stage 1 instead of reusing 04_stage1_classifications.json.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Optional path for a JSON result file.",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    result = run_real_debug(
        debug_dir=args.debug_dir,
        source_path=args.source_path,
        run_stage1=args.run_stage1,
    )
    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

