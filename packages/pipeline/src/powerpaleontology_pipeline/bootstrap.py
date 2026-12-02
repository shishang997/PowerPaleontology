from __future__ import annotations

import os
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[4]

_PACKAGE_NAMES = (
    "core",
    "chunking",
    "document",
    "embedding_adapter",
    "extraction",
    "gemini_adapter",
    "geogpt_adapter",
    "mineru_adapter",
    "retrieval",
)


def load_env(path: Path) -> None:
    """加载项目根目录的 KEY=VALUE 环境变量文件。"""

    if not path.exists():
        return

    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue

        key, value = line.split("=", 1)
        normalized_key = key.strip()
        normalized_value = value.strip()
        if (
            not normalized_key
            or "$" in normalized_key
            or ":" in normalized_key
        ):
            continue
        if (
            len(normalized_value) >= 2
            and normalized_value[0] == normalized_value[-1]
            and normalized_value[0] in {'"', "'"}
        ):
            normalized_value = normalized_value[1:-1]
        os.environ.setdefault(normalized_key, normalized_value)


def ensure_package_paths() -> None:
    """把本地 package 源码目录加入 Python import path。"""

    for package_name in _PACKAGE_NAMES:
        package_src = ROOT / "packages" / package_name / "src"
        if package_src.is_dir():
            package_text = str(package_src)
            if package_text not in sys.path:
                sys.path.insert(0, package_text)
