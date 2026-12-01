from __future__ import annotations

from powerpaleontology_core import ParsedDocument
from powerpaleontology_extraction import MarkdownRegion, select_body_region


def select_region(document: ParsedDocument) -> MarkdownRegion:
    """选择 Introduction 后到 References 前的正文区间。"""

    return select_body_region(document)
