from __future__ import annotations

import argparse
import json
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

from powerpaleontology_pipeline.channels.geogpt_rerank_fill import (  # noqa: E402
    run_geogpt_rerank_fill,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run GeoGPT chunk rerank and field filling.",
    )
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--top-k", type=int, default=5)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    report = run_geogpt_rerank_fill(debug=args.debug, top_k=args.top_k)
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
