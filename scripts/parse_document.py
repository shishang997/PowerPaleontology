from __future__ import annotations

from pathlib import Path

from powerpaleontology_core import ParsedDocument
from powerpaleontology_mineru_adapter.adapter import MinerUAdapterImpl
from powerpaleontology_mineru_adapter.client import MinerUClient


def parse_document(pdf_path: Path) -> ParsedDocument:
    """用 MinerU 把本地 PDF 解析为 ParsedDocument。"""

    with MinerUClient.from_env() as client:
        adapter = MinerUAdapterImpl(client)
        return adapter.parse_file(pdf_path)
