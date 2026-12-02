from __future__ import annotations

from pathlib import Path

from .bootstrap import ROOT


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
