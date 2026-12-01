from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from powerpaleontology_extraction import (
    MentionLocation,
    TaxonScopeCollection,
    build_taxon_scopes,
)


def build_scopes(
    *,
    location: MentionLocation,
    chunk_items: Sequence[Mapping[str, Any]],
) -> TaxonScopeCollection:
    """按 anchor mention 边界为每个 scientific_name 构建唯一 scope。"""

    return build_taxon_scopes(location=location, chunk_items=chunk_items)
