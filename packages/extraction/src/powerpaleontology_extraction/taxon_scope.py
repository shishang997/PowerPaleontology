"""Scope 构建。

scope 按每个 ``scientific_name`` 的 anchor mention 在正文中的阅读顺序构建：

- 当前 scope 从包含当前 anchor mention 的 chunk 开始；
- 如果存在下一个 ``scientific_name`` anchor mention，scope 在包含下一个
  anchor mention 的 chunk 前结束；
- 如果当前名称是最后一个 anchor，scope 在下一个 heading chunk 前结束；
- 如果最后一个 anchor 后面没有 heading，scope 到正文区间最后一个 chunk 结束；
- 不使用 mention 前后 chunk 的扩展窗口，不使用 ``context_radius``；
- 不把所有包含目标名的 chunk 聚合为同一个 scope；
- 每个 ``scientific_name`` 只能有一个 scope，同名非 anchor mention 不生成
  第二个 scope，也不改变 scope 边界；
- 多个不同 anchor 挤在同一 chunk 时，前一个目标 scope 为空，该目标跳过并写
  warning，不得自动扩展或合并 scope。
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from hashlib import sha256
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from .mention_location import MentionLocation
from .taxon_recognition import RecognitionWarning


class TaxonScope(BaseModel):
    """一个目标名称的唯一 chunk 级上下文区间。"""

    model_config = ConfigDict(frozen=True)

    scope_id: str
    document_id: str
    target_verbatim_name: str
    target_scientific_name: str
    target_chunk_id: str
    chunk_ids: tuple[str, ...]
    anchor_mention_id: str
    chunk_seq_start: int
    chunk_seq_end: int
    end_reason: Literal["next_target_or_next_heading"] = (
        "next_target_or_next_heading"
    )


class TaxonScopeCollection(BaseModel):
    """scope 构建阶段的产物。"""

    model_config = ConfigDict(frozen=True)

    document_id: str
    scopes: tuple[TaxonScope, ...]
    warnings: tuple[RecognitionWarning, ...]

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def _stable_id(prefix: str, value: str) -> str:
    digest = sha256(value.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}-{digest}"


def _chunk_items_index(
    location: MentionLocation,
    chunk_items: Sequence[Mapping[str, Any]],
) -> dict[str, str]:
    block_types: dict[str, str] = {}
    for item in chunk_items:
        chunk_id = item.get("chunk_id")
        chunk_seq = item.get("chunk_seq")
        block_type = item.get("block_type")
        if not isinstance(chunk_id, str) or not chunk_id:
            raise ValueError("recognition chunk item has no chunk_id")
        if not isinstance(block_type, str) or not block_type:
            raise ValueError(
                f"recognition chunk {chunk_id} has no block_type"
            )
        if not isinstance(chunk_seq, int) or isinstance(chunk_seq, bool):
            raise ValueError(f"recognition chunk {chunk_id} has no chunk_seq")
        if chunk_id in block_types:
            raise ValueError(f"duplicate recognition chunk_id: {chunk_id}")
        if chunk_seq >= len(location.chunks) or location.chunks[chunk_seq].chunk_id != chunk_id:
            raise ValueError(
                f"recognition chunk_seq does not match located chunk order: "
                f"{chunk_id}"
            )
        block_types[chunk_id] = block_type

    located_chunk_ids = {chunk.chunk_id for chunk in location.chunks}
    if set(block_types) != located_chunk_ids:
        raise ValueError(
            "recognition chunk items do not cover the located chunks"
        )
    return block_types


def build_taxon_scopes(
    *,
    location: MentionLocation,
    chunk_items: Sequence[Mapping[str, Any]],
) -> TaxonScopeCollection:
    """从 mention 定位结果构建每个目标名称的唯一 scope。"""

    if not location.chunks:
        raise ValueError("located chunks must not be empty")

    block_types = _chunk_items_index(location, chunk_items)

    chunk_seq_by_id: dict[str, int] = {
        chunk.chunk_id: chunk_seq
        for chunk_seq, chunk in enumerate(location.chunks)
    }
    chunk_id_by_seq: dict[int, str] = {
        chunk_seq: chunk.chunk_id
        for chunk_seq, chunk in enumerate(location.chunks)
    }
    last_chunk_seq = len(location.chunks) - 1

    mentions_by_name: dict[str, list] = {}
    for mention in location.mentions:
        mentions_by_name.setdefault(mention.scientific_name, []).append(
            mention
        )

    anchors = []
    for scientific_name, group in mentions_by_name.items():
        anchor_mentions = [
            mention for mention in group if mention.is_anchor
        ]
        if len(anchor_mentions) != 1:
            raise ValueError(
                f"scientific_name {scientific_name!r} must have exactly one "
                f"anchor mention, got {len(anchor_mentions)}"
            )
        anchor = anchor_mentions[0]
        if chunk_seq_by_id.get(anchor.chunk_id) != anchor.chunk_seq:
            raise ValueError(
                f"anchor mention chunk_seq does not match chunk order: "
                f"{anchor.chunk_id}"
            )
        anchors.append(anchor)

    anchors.sort(
        key=lambda anchor: (
            anchor.chunk_seq,
            anchor.char_start,
            anchor.char_end,
            anchor.mention_id,
        )
    )

    warnings: list[RecognitionWarning] = []
    scopes: list[TaxonScope] = []

    for index, anchor in enumerate(anchors):
        chunk_seq_start = anchor.chunk_seq

        if index + 1 < len(anchors):
            chunk_seq_end = anchors[index + 1].chunk_seq - 1
        else:
            heading_seq = next(
                (
                    chunk_seq
                    for chunk_seq, chunk in enumerate(location.chunks)
                    if chunk_seq > chunk_seq_start
                    and block_types[chunk.chunk_id] == "heading"
                ),
                None,
            )
            chunk_seq_end = (
                heading_seq - 1
                if heading_seq is not None
                else last_chunk_seq
            )

        if chunk_seq_end < chunk_seq_start:
            warnings.append(
                RecognitionWarning(
                    code="empty_scope",
                    message=(
                        f"empty scope skipped for {anchor.scientific_name}: "
                        f"next anchor shares chunk {anchor.chunk_id}"
                    ),
                )
            )
            continue

        chunk_ids = tuple(
            chunk_id_by_seq[chunk_seq]
            for chunk_seq in range(chunk_seq_start, chunk_seq_end + 1)
        )
        scopes.append(
            TaxonScope(
                scope_id=_stable_id(
                    "scope",
                    "|".join(
                        (
                            location.document_id,
                            anchor.scientific_name,
                            str(chunk_seq_start),
                        )
                    ),
                ),
                document_id=location.document_id,
                target_verbatim_name=anchor.verbatim_name,
                target_scientific_name=anchor.scientific_name,
                target_chunk_id=anchor.chunk_id,
                chunk_ids=chunk_ids,
                anchor_mention_id=anchor.mention_id,
                chunk_seq_start=chunk_seq_start,
                chunk_seq_end=chunk_seq_end,
            )
        )

    scopes.sort(
        key=lambda scope: (
            scope.chunk_seq_start,
            scope.chunk_seq_end,
            scope.target_scientific_name,
            scope.scope_id,
        )
    )

    return TaxonScopeCollection(
        document_id=location.document_id,
        scopes=tuple(scopes),
        warnings=tuple(warnings),
    )
