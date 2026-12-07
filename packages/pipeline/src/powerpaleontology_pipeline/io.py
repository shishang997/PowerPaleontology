from __future__ import annotations

from pathlib import Path

from .bootstrap import ROOT


def resolve_input_path(value: str | Path) -> Path:
    """Resolve a path relative to the project root and validate it exists."""

    path = Path(value).expanduser()
    if not path.is_absolute():
        path = ROOT / path
    path = path.resolve()
    if path.suffix.casefold() not in {".json", ".pdf"}:
        raise ValueError("input path must be a MinerU JSON or PDF file")
    if not path.is_file():
        raise FileNotFoundError(f"PDF file does not exist: {path}")
    return path
