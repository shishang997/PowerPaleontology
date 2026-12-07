from __future__ import annotations

from pathlib import Path

from powerpaleontology_core import ParsedDocument
from powerpaleontology_mineru_adapter.adapter import MinerUAdapterImpl
from powerpaleontology_mineru_adapter.client import MinerUClient
from powerpaleontology_mineru_adapter.parser import parse_mineru_middle_json_file


def parse_document(pdf_path: Path) -> ParsedDocument:
    """用 MinerU 把本地 PDF 解析为 ParsedDocument。"""

    with MinerUClient.from_env() as client:
        adapter = MinerUAdapterImpl(client)
        return adapter.parse_file(pdf_path)


def parse_document_json(json_path: Path) -> ParsedDocument:
    """Parse a local MinerU middle JSON file without PDF re-matching."""

    return parse_mineru_middle_json_file(json_path=json_path)
