from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict


class MarkdownRegion(BaseModel):
    """选定的 Markdown 正文区间。"""

    model_config = ConfigDict(frozen=True)

    document_id: str
    source_path: str
    start_char: int
    end_char: int
    text: str
    block_ids: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")
