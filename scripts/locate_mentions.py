from __future__ import annotations

from collections.abc import Sequence

from powerpaleontology_core import Chunk
from powerpaleontology_extraction import MentionLocation, TaxonRecognition, locate_mentions


def locate(
    *,
    recognition: TaxonRecognition,
    chunks: Sequence[Chunk],
) -> MentionLocation:
    """校验识别结果并映射到 chunk、自然句和 section。"""

    return locate_mentions(recognition=recognition, chunks=chunks)
