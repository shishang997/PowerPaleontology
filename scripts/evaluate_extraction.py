from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
for package_name in ("extraction",):
    package_src = ROOT / "packages" / package_name / "src"
    if package_src.is_dir():
        sys.path.insert(0, str(package_src))

from powerpaleontology_extraction.evaluation import evaluate_extraction_report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Evaluate evidence quality, citation validity, cross-taxa "
            "contamination, field-level P/R, and runtime for a "
            "run_full_document_extraction report."
        )
    )
    parser.add_argument(
        "--extraction",
        type=Path,
        required=True,
        help="full_extraction JSON produced by run_full_document_extraction.py.",
    )
    parser.add_argument(
        "--gold",
        type=Path,
        default=None,
        help=(
            "Optional gold annotation JSON. Without it, field P/R and evidence "
            "recall are omitted and only auditable proxy metrics are reported."
        ),
    )
    parser.add_argument(
        "--field-match",
        choices=["exact", "contains"],
        default="exact",
        help=(
            "Comparison mode for field values. 'contains' is useful when gold "
            "phrases are shorter than extracted sentences."
        ),
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Evaluation JSON path; defaults to *.evaluation.json.",
    )
    return parser


def load_json(path: Path) -> dict[str, Any]:
    resolved = path.expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"Input JSON does not exist: {resolved}")
    payload = json.loads(resolved.read_text(encoding="utf-8-sig"))
    if not isinstance(payload, dict):
        raise ValueError(f"Input JSON must be an object: {resolved}")
    return payload


def write_json_atomic(payload: dict[str, Any], output_path: Path) -> None:
    output_path = output_path.expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{output_path.name}.",
        suffix=".tmp",
        dir=str(output_path.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, output_path)
    except Exception:
        Path(temporary_name).unlink(missing_ok=True)
        raise


def main() -> None:
    args = build_parser().parse_args()
    extraction_path = args.extraction.expanduser().resolve()
    report = load_json(extraction_path)
    gold = load_json(args.gold) if args.gold is not None else None
    evaluation = evaluate_extraction_report(report, gold=gold, field_match=args.field_match)
    evaluation["extraction_path"] = str(extraction_path)
    if args.gold is not None:
        evaluation["gold_path"] = str(args.gold.expanduser().resolve())

    output_path = (
        args.output.expanduser().resolve()
        if args.output is not None
        else extraction_path.with_suffix(".evaluation.json")
    )
    write_json_atomic(evaluation, output_path)
    print(
        json.dumps(
            {
                "output": str(output_path),
                "coverage": evaluation["coverage"],
                "metrics": evaluation["metrics"],
                "limitations": evaluation["limitations"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
