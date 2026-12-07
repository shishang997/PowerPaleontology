from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

pipeline_src = ROOT / "packages" / "pipeline" / "src"
if str(pipeline_src) not in sys.path:
    sys.path.insert(0, str(pipeline_src))

from powerpaleontology_pipeline.bootstrap import (  # noqa: E402
    ensure_package_paths,
)

ensure_package_paths()

from powerpaleontology_pipeline.channels.gemini_recognition import (  # noqa: E402
    run_gemini_recognition,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run Gemini entity recognition for one MinerU JSON or PDF.",
    )
    sources = parser.add_mutually_exclusive_group(required=True)
    sources.add_argument("--json", type=Path, dest="json_path")
    sources.add_argument("--pdf", type=Path)
    parser.add_argument("--debug", action="store_true")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    run_gemini_recognition(
        document_json_path=args.json_path,
        pdf_path=args.pdf,
        debug=args.debug,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
