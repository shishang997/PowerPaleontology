from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT_DIR = ROOT / "data" / "output"
DEFAULT_DEBUG_DIR = DEFAULT_OUTPUT_DIR / "debug"

_PACKAGE_NAMES = (
    "core",
    "chunking",
    "embedding_adapter",
    "extraction",
    "gemini_adapter",
    "geogpt_adapter",
    "mineru_adapter",
    "retrieval",
)


class PipelineError(Exception):
    """一个 pipeline 阶段的包装异常。"""

    def __init__(self, stage: str, error: Exception) -> None:
        self.stage = stage
        self.error = error
        super().__init__(f"{stage} failed: {error}")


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


def resolve_input_path(value: str | Path) -> Path:
    """把相对路径解析到项目根目录，并校验 PDF 文件存在。"""

    path = Path(value).expanduser()
    if not path.is_absolute():
        path = ROOT / path
    path = path.resolve()
    if path.suffix.casefold() != ".pdf":
        raise ValueError("input path must be a PDF file")
    if not path.is_file():
        raise FileNotFoundError(f"PDF file does not exist: {path}")
    return path


def write_json_atomic(path: Path, payload: Any) -> None:
    """原子写出 UTF-8 JSON 文件。"""

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary_path.replace(path)


def bbox_payload(bbox: Any | None) -> dict[str, float] | None:
    if bbox is None:
        return None
    return {
        "x0": bbox.x0,
        "x1": bbox.x1,
        "y0": bbox.y0,
        "y1": bbox.y1,
    }


def page_span_payload(span: Any) -> dict[str, Any]:
    return {
        "page_no": span.page_no,
        "bbox": bbox_payload(span.bbox),
    }


def block_payload(block: Any) -> dict[str, Any]:
    return {
        "block_id": block.block_id,
        "page_no": block.page_no,
        "block_type": block.block_type,
        "section": block.section,
        "text": block.text,
        "bbox": bbox_payload(block.bbox),
    }


def chunk_payload(chunk: Any, chunk_seq: int) -> dict[str, Any]:
    return {
        "chunk_id": chunk.chunk_id,
        "document_id": chunk.document_id,
        "chunk_seq": chunk_seq,
        "page_no": chunk.page_no,
        "block_ids": list(chunk.block_ids),
        "section": chunk.section,
        "text": chunk.text,
        "bbox": bbox_payload(chunk.bbox),
        "page_spans": [
            page_span_payload(span) for span in chunk.page_spans
        ],
    }


def document_payload(document: Any) -> dict[str, Any]:
    return {
        "document_id": document.document_id,
        "source_path": document.source_path,
        "title": document.title,
        "page_count": len(document.pages),
        "block_count": len(document.blocks),
        "pages": [
            {
                "page_no": page.page_no,
                "width": page.width,
                "height": page.height,
            }
            for page in document.pages
        ],
        "blocks": [block_payload(block) for block in document.blocks],
    }
