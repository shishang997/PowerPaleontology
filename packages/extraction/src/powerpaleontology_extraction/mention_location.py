"""Mention 定位与 section 合并。

用识别返回的 ``verbatim_name`` 回到 chunk 中精确匹配 mention：

- 遍历 chunk 并执行精确字符串匹配；
- 每个出现位置都生成本地 ``TaxonMention``；
- 模型返回的 anchor_chunk_id 优先；无效时选择 chunk 文本最短的精确匹配作为
  anchor；
- 用该 chunk 内的自然句边界提取 ``sentence_text``；
- 同一 chunk 内有多个自然句提到同一目标时，chunk 级 mention 索引只记录一次
  ``chunk_id``；完整 mention 记录保留多个字符区间；
- 按 ``{heading} :: {verbatim_name_1} :: {verbatim_name_2}`` 合并 section；
  heading 为空时使用 ``{verbatim_name_1} :: {verbatim_name_2}``。

自然句切分沿用现有句子边界规则，并按方案要求不拆分缩写、图版号或坐标；
找不到 ``verbatim_name`` 的目标逐条写入 warning，不进入后续 scope 构建。
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from pydantic import BaseModel, ConfigDict

from powerpaleontology_core import Chunk

from .taxon_recognition import (
    _stable_id,
    RecognitionWarning,
    TaxonRecognitionTarget,
    TaxonMention,
    TaxonRecognition,
)


_SENTENCE_BOUNDARY_PATTERN = re.compile(
    r"(?<=[.!?])\s+(?=[A-Z0-9(\"])",
)

# 受控缩写守卫：命中这些 token 后的句子边界不成立，
# 避免拆分缩写、图版号、页码或坐标（如 ``sp. cf.``、``pl. 2``、``p. 12``）。
_GUARDED_ABBREVIATIONS = frozenset(
    {
        "sp.",
        "spp.",
        "cf.",
        "cfr.",
        "aff.",
        "e.g.",
        "i.e.",
        "etc.",
        "et al.",
        "var.",
        "subsp.",
        "s.l.",
        "s.s.",
        "p.",
        "pp.",
        "pl.",
        "pls.",
        "fig.",
        "figs.",
        "v.",
        "vs.",
        "no.",
        "nos.",
        "vol.",
        "nov.",
        "gen.",
        "emend.",
        "non.",
        "nec.",
        "ser.",
        "n.",
        "prox.",
        "quoad.",
    }
)

_SENTENCE_TOKEN_PATTERN = re.compile(r"\S+$")


class MentionLocation(BaseModel):
    """mention 定位与 section 合并后的产物。"""

    model_config = ConfigDict(frozen=True)

    document_id: str
    mentions: tuple[TaxonMention, ...]
    chunks: tuple[Chunk, ...]
    chunk_ids_by_taxon: Mapping[str, tuple[str, ...]]
    warnings: tuple[RecognitionWarning, ...]

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def _is_guarded_boundary(text: str, boundary_start: int) -> bool:
    token_match = _SENTENCE_TOKEN_PATTERN.search(text, 0, boundary_start)
    if token_match is None:
        return False
    return token_match.group(0).lower() in _GUARDED_ABBREVIATIONS


def split_natural_sentences(text: str) -> list[tuple[int, int, str]]:
    """按现有句子边界规则切分自然句，返回 (char_start, char_end, text)。"""

    sentences: list[tuple[int, int, str]] = []
    cursor = 0
    while cursor < len(text):
        while cursor < len(text) and text[cursor].isspace():
            cursor += 1
        if cursor >= len(text):
            break

        match = _SENTENCE_BOUNDARY_PATTERN.search(text, cursor)
        while match is not None and _is_guarded_boundary(text, match.start()):
            match = _SENTENCE_BOUNDARY_PATTERN.search(text, match.end())

        if match is None:
            end = len(text)
            next_cursor = len(text)
        else:
            end = match.start()
            next_cursor = match.end()

        raw_sentence = text[cursor:end]
        sentence_text = raw_sentence.strip()
        if sentence_text:
            leading_whitespace = len(raw_sentence) - len(raw_sentence.lstrip())
            char_start = cursor + leading_whitespace
            char_end = char_start + len(sentence_text)
            sentences.append((char_start, char_end, sentence_text))
        cursor = next_cursor

    return sentences


def locate_mentions(
    *,
    recognition: TaxonRecognition,
    chunks: Sequence[Chunk],
    block_types: Mapping[str, str] | None = None,
) -> MentionLocation:
    """把识别结果映射到 chunk 与自然句，并合并 chunk section。"""

    if not chunks:
        raise ValueError("chunks must not be empty")

    chunks_by_id: dict[str, tuple[int, Chunk]] = {}
    for chunk_seq, chunk in enumerate(chunks):
        if chunk.chunk_id in chunks_by_id:
            raise ValueError(f"duplicate chunk_id: {chunk.chunk_id}")
        if chunk.document_id != recognition.document_id:
            raise ValueError(
                "chunks document_id does not match recognition document_id"
            )
        chunks_by_id[chunk.chunk_id] = (chunk_seq, chunk)

    sentences_by_chunk: dict[str, list[tuple[int, int, str]]] = {}

    def sentences_for(chunk: Chunk) -> list[tuple[int, int, str]]:
        sentences = sentences_by_chunk.get(chunk.chunk_id)
        if sentences is None:
            sentences = split_natural_sentences(chunk.text)
            sentences_by_chunk[chunk.chunk_id] = sentences
        return sentences

    global_sentences: list[tuple[int, str, tuple[int, int, str]]] = []
    for chunk_seq, chunk in enumerate(chunks):
        for sentence in sentences_for(chunk):
            global_sentences.append((chunk_seq, chunk.chunk_id, sentence))

    def containing_sentence_index(
        *,
        chunk_seq: int,
        char_start: int,
        char_end: int,
    ) -> int | None:
        for index, (sentence_chunk_seq, _, sentence) in enumerate(
            global_sentences
        ):
            if (
                sentence_chunk_seq == chunk_seq
                and sentence[0] <= char_start
                and char_end <= sentence[1]
            ):
                return index
        return None

    candidate_matches: dict[
        int,
        list[tuple[int, TaxonRecognitionTarget, int, int, int, str]],
    ] = {}
    for target_index, target in enumerate(recognition.targets):
        for chunk_seq, chunk in enumerate(chunks):
            search_from = 0
            while True:
                char_start = chunk.text.find(
                    target.verbatim_name,
                    search_from,
                )
                if char_start < 0:
                    break

                char_end = char_start + len(target.verbatim_name)
                sentence_index = containing_sentence_index(
                    chunk_seq=chunk_seq,
                    char_start=char_start,
                    char_end=char_end,
                )
                sentence_text = (
                    global_sentences[sentence_index][2][2]
                    if sentence_index is not None
                    else ""
                )
                candidate_matches.setdefault(target_index, []).append(
                    (
                        sentence_index or 0,
                        target,
                        chunk_seq,
                        char_start,
                        char_end,
                        sentence_text,
                    )
                )
                search_from = char_end

    warnings: list[RecognitionWarning] = []
    mentions_by_chunk: dict[str, list[TaxonMention]] = {}
    located_mentions: list[TaxonMention] = []

    for target_index, target in enumerate(recognition.targets):
        matches = candidate_matches.get(target_index, [])
        if not matches:
            warnings.append(
                RecognitionWarning(
                    code="verbatim_name_not_found",
                    message=(
                        f"verbatim_name not found in chunks: "
                        f"{target.verbatim_name!r}"
                    ),
                )
            )
            continue

        chunks_by_id = {
            chunk.chunk_id: (chunk_seq, chunk)
            for chunk_seq, chunk in enumerate(chunks)
        }
        anchor_chunk_record = chunks_by_id.get(target.anchor_chunk_id)
        anchor_chunk_matches = (
            [
                match
                for match in matches
                if match[2] == anchor_chunk_record[0]
            ]
            if anchor_chunk_record is not None
            else []
        )
        anchor_match: tuple[Any, ...] | None = None
        if anchor_chunk_record is None:
            warnings.append(
                RecognitionWarning(
                    code="anchor_chunk_id_not_found",
                    message=(
                        f"anchor_chunk_id does not exist for "
                        f"{target.verbatim_name!r}: "
                        f"{target.anchor_chunk_id!r}"
                    ),
                )
            )
        elif not anchor_chunk_matches:
            warnings.append(
                RecognitionWarning(
                    code="anchor_chunk_id_no_verbatim_match",
                    message=(
                        "anchor_chunk_id does not contain verbatim_name; "
                        f"falling back for {target.verbatim_name!r}"
                    ),
                )
            )

        if anchor_chunk_matches:
            anchor_match = anchor_chunk_matches[0]
        else:
            anchor_match = min(
                matches,
                key=lambda match: (
                    len(chunks[match[2]].text),
                    (
                        block_types.get(chunks[match[2]].chunk_id)
                        != "heading"
                    )
                    if block_types is not None
                    else True,
                    match[2],
                    match[3],
                ),
            )
            if anchor_chunk_record is not None:
                warnings.append(
                    RecognitionWarning(
                        code="anchor_selected_by_shortest_chunk",
                        message=(
                            "selected anchor by shortest chunk text for "
                            f"{target.verbatim_name!r}"
                        ),
                    )
                )

        for match in matches:
            _, _, chunk_seq, char_start, char_end, sentence_text = match
            located_mention = TaxonMention(
                mention_id=_stable_id(
                    "mention",
                    "|".join(
                        (
                            recognition.document_id,
                            chunks[chunk_seq].chunk_id,
                            str(char_start),
                            str(char_end),
                            target.verbatim_name,
                        )
                    ),
                ),
                document_id=recognition.document_id,
                chunk_id=chunks[chunk_seq].chunk_id,
                chunk_seq=chunk_seq,
                verbatim_name=target.verbatim_name,
                scientific_name=target.scientific_name,
                taxon_level=target.taxon_level,
                is_anchor=match == anchor_match,
                sentence_text=sentence_text,
                char_start=char_start,
                char_end=char_end,
            )
            located_mentions.append(located_mention)
            mentions_by_chunk.setdefault(located_mention.chunk_id, []).append(
                located_mention
            )

    located_mentions.sort(
        key=lambda mention: (
            mention.chunk_seq,
            mention.char_start,
            mention.char_end,
            mention.mention_id,
        ),
    )

    updated_chunks = list(chunks)
    for chunk_id, chunk_mentions in mentions_by_chunk.items():
        chunk = chunks_by_id[chunk_id][1]

        names: list[str] = []
        seen_scientific_names: set[str] = set()
        for chunk_mention in chunk_mentions:
            if chunk_mention.scientific_name in seen_scientific_names:
                continue
            seen_scientific_names.add(chunk_mention.scientific_name)
            names.append(chunk_mention.verbatim_name)

        if chunk.section:
            section = " :: ".join((chunk.section, *names))
        else:
            section = " :: ".join(names)

        updated_chunks[chunks_by_id[chunk_id][0]] = replace(
            chunk,
            section=section,
        )

    chunk_ids_by_taxon: dict[str, list[str]] = {}
    for located_mention in located_mentions:
        chunk_ids = chunk_ids_by_taxon.setdefault(
            located_mention.scientific_name,
            [],
        )
        if located_mention.chunk_id not in chunk_ids:
            chunk_ids.append(located_mention.chunk_id)

    return MentionLocation(
        document_id=recognition.document_id,
        mentions=tuple(located_mentions),
        chunks=tuple(updated_chunks),
        chunk_ids_by_taxon={
            scientific_name: tuple(chunk_ids)
            for scientific_name, chunk_ids in chunk_ids_by_taxon.items()
        },
        warnings=tuple(warnings),
    )
