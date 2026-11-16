from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from .sentence_retrieval import SentenceRetrievalResult


EvidenceUnitRole = Literal["direct", "comparison", "section_context", "ambiguous"]

_SENTENCE_BOUNDARY_PATTERN = re.compile(
    r"(?<=[.!?])\s+(?=[A-Z0-9(\"'])",
)
_PARAGRAPH_BOUNDARY_PATTERN = re.compile(r"\n\s*\n+")


class TaxonMentionRecord(BaseModel):
    """mention index 中的一条类群提及。"""

    model_config = ConfigDict(frozen=True, extra="ignore")

    mention_id: str
    document_id: str
    chunk_id: str
    page_no: int
    section: str | None
    block_ids: tuple[str, ...]
    normalized_name: str
    taxon_level: str
    raw_name: str
    char_start: int
    char_end: int
    sentence_id: str
    sentence_text: str
    quote_context: str


class SentenceIndexEntry(BaseModel):
    """chunk 内切分出的一个句子。"""

    model_config = ConfigDict(frozen=True)

    sentence_id: str
    document_id: str
    chunk_id: str
    block_ids: tuple[str, ...]
    paragraph_id: str
    page_no: int
    section: str | None
    text: str
    char_start: int
    char_end: int
    sentence_no: int


class EvidenceUnit(BaseModel):
    """抽取 prompt 使用的最小可溯源证据单元。"""

    model_config = ConfigDict(frozen=True)

    unit_id: str
    document_id: str
    chunk_id: str
    block_ids: tuple[str, ...]
    paragraph_id: str
    page_no: int
    section: str | None
    sentence_id: str
    text: str
    char_start: int
    char_end: int
    role: EvidenceUnitRole
    retrieval_score: float | None = None
    target_mention_ids: tuple[str, ...] = Field(default_factory=tuple)
    mention_ids: tuple[str, ...] = Field(default_factory=tuple)
    other_taxon_names: tuple[str, ...] = Field(default_factory=tuple)


def _stable_id(prefix: str, value: str) -> str:
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}-{digest}"


def _split_sentences(
    *,
    document_id: str,
    chunk: Any,
) -> list[SentenceIndexEntry]:
    text = chunk.text or ""
    entries: list[SentenceIndexEntry] = []
    paragraph_ranges: list[tuple[int, int]] = []
    paragraph_cursor = 0
    for match in _PARAGRAPH_BOUNDARY_PATTERN.finditer(text):
        paragraph_ranges.append((paragraph_cursor, match.start()))
        paragraph_cursor = match.end()
    paragraph_ranges.append((paragraph_cursor, len(text)))

    cursor = 0
    sentence_no = 0
    while cursor < len(text):
        while cursor < len(text) and text[cursor].isspace():
            cursor += 1
        if cursor >= len(text):
            break

        match = _SENTENCE_BOUNDARY_PATTERN.search(text, cursor)
        if match is None:
            start, end = cursor, len(text)
            cursor = len(text)
        else:
            start, end = cursor, match.start()
            cursor = match.end()

        sentence_text = text[start:end].strip()
        if not sentence_text:
            continue
        sentence_no += 1
        leading_ws = len(text[start:end]) - len(text[start:end].lstrip())
        actual_start = start + leading_ws
        actual_end = actual_start + len(sentence_text)
        paragraph_no = (
            len(_PARAGRAPH_BOUNDARY_PATTERN.findall(text[:actual_start])) + 1
        )
        entries.append(
            SentenceIndexEntry(
                sentence_id=f"{chunk.chunk_id}-sentence-{sentence_no:04d}",
                document_id=document_id,
                chunk_id=chunk.chunk_id,
                block_ids=tuple(chunk.block_ids),
                paragraph_id=f"{chunk.chunk_id}-paragraph-{paragraph_no:04d}",
                page_no=chunk.page_no,
                section=chunk.section,
                text=sentence_text,
                char_start=actual_start,
                char_end=actual_end,
                sentence_no=sentence_no,
            )
        )
    return entries


def build_sentence_index(chunks: Iterable[Any]) -> list[SentenceIndexEntry]:
    """把现有 chunk 拆成带原始偏移的句子索引。"""

    entries: list[SentenceIndexEntry] = []
    for chunk in chunks:
        entries.extend(_split_sentences(document_id=chunk.document_id, chunk=chunk))
    return entries


def _discovery_mentions(report: dict[str, Any]) -> list[dict[str, Any]]:
    mentions = report.get("mentions")
    if isinstance(mentions, list):
        return [item for item in mentions if isinstance(item, dict)]

    derived: list[dict[str, Any]] = []
    for taxon in report.get("unique_taxa", []):
        if not isinstance(taxon, dict):
            continue
        evidence = taxon.get("evidence", [])
        if isinstance(evidence, list):
            derived.extend(item for item in evidence if isinstance(item, dict))
    return derived


def _sentence_contains_offset(
    entry: SentenceIndexEntry,
    char_start: int,
    char_end: int,
) -> bool:
    return char_start < entry.char_end and char_end > entry.char_start


def build_mention_index(
    *,
    report: dict[str, Any],
    chunks: Sequence[Any],
    sentences: Sequence[SentenceIndexEntry] | None = None,
) -> list[TaxonMentionRecord]:
    """从 discover_taxa 报告和现有 chunks 构建 mention index。"""

    sentences = sentences if sentences is not None else build_sentence_index(chunks)
    sentences_by_chunk: dict[str, list[SentenceIndexEntry]] = {}
    for entry in sentences:
        sentences_by_chunk.setdefault(entry.chunk_id, []).append(entry)

    chunk_by_id = {chunk.chunk_id: chunk for chunk in chunks}
    seen: set[tuple[str, str, int, int, str]] = set()
    mentions: list[TaxonMentionRecord] = []

    for item in _discovery_mentions(report):
        document_id = item.get("document_id")
        chunk_id = item.get("chunk_id")
        if not isinstance(document_id, str) or not isinstance(chunk_id, str):
            continue
        chunk = chunk_by_id.get(chunk_id)
        if chunk is None or chunk.document_id != document_id:
            continue

        raw_name = item.get("raw_name")
        normalized_name = item.get("normalized_name")
        taxon_level = item.get("taxon_level")
        if not isinstance(raw_name, str) or not isinstance(normalized_name, str):
            continue
        if not isinstance(taxon_level, str):
            taxon_level = "unknown"

        char_start = item.get("start")
        char_end = item.get("end")
        if not isinstance(char_start, int) or not isinstance(char_end, int):
            continue
        if char_start < 0 or char_end <= char_start or char_end > len(chunk.text or ""):
            continue

        dedup_key = (
            document_id,
            chunk_id,
            char_start,
            char_end,
            normalized_name.casefold(),
        )
        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        matching_sentences = [
            entry
            for entry in sentences_by_chunk.get(chunk_id, [])
            if _sentence_contains_offset(entry, char_start, char_end)
        ]
        if matching_sentences:
            sentence = matching_sentences[0]
        else:
            sentence = SentenceIndexEntry(
                sentence_id=f"{chunk_id}-sentence-0000",
                document_id=document_id,
                chunk_id=chunk_id,
                block_ids=tuple(chunk.block_ids),
                paragraph_id=f"{chunk_id}-paragraph-0000",
                page_no=chunk.page_no,
                section=chunk.section,
                text=(chunk.text or "")[char_start:char_end],
                char_start=char_start,
                char_end=char_end,
                sentence_no=0,
            )

        mentions.append(
            TaxonMentionRecord(
                mention_id=_stable_id(
                    "mention",
                    "|".join((document_id, chunk_id, str(char_start), str(char_end), normalized_name.casefold())),
                ),
                document_id=document_id,
                chunk_id=chunk_id,
                page_no=chunk.page_no,
                section=chunk.section,
                block_ids=tuple(chunk.block_ids),
                normalized_name=normalized_name,
                taxon_level=taxon_level,
                raw_name=raw_name,
                char_start=char_start,
                char_end=char_end,
                sentence_id=sentence.sentence_id,
                sentence_text=sentence.text,
                quote_context=sentence.text,
            )
        )

    return sorted(
        mentions,
        key=lambda item: (item.document_id, item.chunk_id, item.char_start, item.char_end, item.normalized_name.casefold()),
    )


def serialize_mention_index(
    *,
    report: dict[str, Any],
    mentions: Sequence[TaxonMentionRecord],
) -> dict[str, Any]:
    """生成 mention index JSON。"""

    return {
        "mention_count": len(mentions),
        "mentions": [mention.model_dump(mode="json") for mention in mentions],
        "source_report": report.get("document_id"),
    }


def _taxon_matches_target(
    *,
    mention_name: str,
    mention_level: str,
    target_name: str,
    target_level: str,
) -> bool:
    mention_fold = mention_name.strip().casefold()
    target_fold = target_name.strip().casefold()
    if not mention_fold or not target_fold:
        return False
    if mention_fold == target_fold:
        return True

    target_is_lower_rank = target_level not in {"genus", "subgenus"}
    mention_is_lower_rank = mention_level not in {"genus", "subgenus"}
    if target_is_lower_rank or mention_is_lower_rank:
        return False
    return False


def _evidence_unit(
    sentence: SentenceIndexEntry,
    *,
    role: EvidenceUnitRole,
    mentions: Sequence[TaxonMentionRecord],
    target_mention_ids: Sequence[str],
) -> EvidenceUnit:
    local_mentions = [mention for mention in mentions if mention.sentence_id == sentence.sentence_id]
    target_ids = set(target_mention_ids)
    all_names = {mention.normalized_name for mention in local_mentions}
    target_names = {mention.normalized_name for mention in local_mentions if mention.mention_id in target_ids}
    return EvidenceUnit(
        unit_id=_stable_id("unit", "|".join((sentence.document_id, sentence.chunk_id, sentence.sentence_id, role))),
        document_id=sentence.document_id,
        chunk_id=sentence.chunk_id,
        block_ids=sentence.block_ids,
        paragraph_id=sentence.paragraph_id,
        page_no=sentence.page_no,
        section=sentence.section,
        sentence_id=sentence.sentence_id,
        text=sentence.text,
        char_start=sentence.char_start,
        char_end=sentence.char_end,
        role=role,
        target_mention_ids=tuple(dict.fromkeys(target_mention_ids)),
        mention_ids=tuple(mention.mention_id for mention in local_mentions),
        other_taxon_names=tuple(sorted(all_names - target_names, key=str.casefold)),
    )


def build_taxon_evidence_pack(
    *,
    target_taxon: str,
    taxon_level: str,
    mentions: Sequence[TaxonMentionRecord],
    sentences: Sequence[SentenceIndexEntry],
    context_radius: int = 2,
    include_paragraph_context: bool = True,
    include_section_context: bool = True,
    retrieval_results: Sequence["SentenceRetrievalResult"] | None = None,
) -> dict[str, Any]:
    """构建一个类群专属的 mention-anchored evidence pack。"""

    if context_radius < 0:
        raise ValueError("context_radius must be non-negative")

    sentences_by_chunk: dict[str, list[SentenceIndexEntry]] = {}
    for sentence in sentences:
        sentences_by_chunk.setdefault(sentence.chunk_id, []).append(sentence)

    sentences_by_id = {sentence.sentence_id: sentence for sentence in sentences}
    mentions_by_sentence: dict[str, list[TaxonMentionRecord]] = {}
    for mention in mentions:
        mentions_by_sentence.setdefault(mention.sentence_id, []).append(mention)

    target_mentions = [
        mention
        for mention in mentions
        if _taxon_matches_target(
            mention_name=mention.normalized_name,
            mention_level=mention.taxon_level,
            target_name=target_taxon,
            target_level=taxon_level,
        )
    ]

    role_by_sentence: dict[str, EvidenceUnitRole] = {}
    target_mentions_by_sentence: dict[str, list[str]] = {}
    for mention in target_mentions:
        target_mentions_by_sentence.setdefault(mention.sentence_id, []).append(mention.mention_id)

    for mention in target_mentions:
        sentence = sentences_by_id.get(mention.sentence_id)
        if sentence is None:
            continue
        local_mentions = mentions_by_sentence.get(sentence.sentence_id, [])
        has_other_taxon = any(
            not _taxon_matches_target(
                mention_name=item.normalized_name,
                mention_level=item.taxon_level,
                target_name=target_taxon,
                target_level=taxon_level,
            )
            for item in local_mentions
        )
        role_by_sentence[sentence.sentence_id] = "comparison" if has_other_taxon else "direct"

        chunk_sentences = sentences_by_chunk[sentence.chunk_id]
        local_position = chunk_sentences.index(sentence)
        for offset in range(-context_radius, context_radius + 1):
            position = local_position + offset
            if position < 0 or position >= len(chunk_sentences):
                continue
            context_sentence = chunk_sentences[position]
            if context_sentence.sentence_id not in role_by_sentence:
                role_by_sentence[context_sentence.sentence_id] = "section_context"

    role_priority = {"direct": 0, "comparison": 1, "section_context": 2, "ambiguous": 3}
    direct_sections = {
        mention_sentence.section
        for mention_sentence in (
            sentences_by_id.get(item.sentence_id) for item in target_mentions
        )
        if mention_sentence is not None
    }
    if include_paragraph_context:
        target_paragraph_ids = {
            mention_sentence.paragraph_id
            for mention_sentence in (
                sentences_by_id.get(item.sentence_id) for item in target_mentions
            )
            if mention_sentence is not None
        }
        for sentence in sentences:
            if (
                sentence.paragraph_id in target_paragraph_ids
                and sentence.sentence_id not in role_by_sentence
            ):
                role_by_sentence[sentence.sentence_id] = "section_context"

    if include_section_context:
        for sentence in sentences:
            if (
                sentence.section in direct_sections
                and sentence.sentence_id not in role_by_sentence
            ):
                role_by_sentence[sentence.sentence_id] = "section_context"

    for sentence_id, role in list(role_by_sentence.items()):
        if role != "section_context":
            continue
        local_mentions = mentions_by_sentence.get(sentence_id, [])
        has_target = any(
            _taxon_matches_target(
                mention_name=item.normalized_name,
                mention_level=item.taxon_level,
                target_name=target_taxon,
                target_level=taxon_level,
            )
            for item in local_mentions
        )
        if local_mentions and not has_target:
            role_by_sentence[sentence_id] = "ambiguous"

    ambiguous_units: list[EvidenceUnit] = []
    retrieval_score_by_sentence = {
        result.sentence.sentence_id: result.score
        for result in (retrieval_results or [])
    }
    for result in retrieval_results or []:
        sentence_id = result.sentence.sentence_id
        if sentence_id in role_by_sentence:
            local_mentions_for_override = mentions_by_sentence.get(sentence_id, [])
            has_target_for_override = any(
                _taxon_matches_target(
                    mention_name=item.normalized_name,
                    mention_level=item.taxon_level,
                    target_name=target_taxon,
                    target_level=taxon_level,
                )
                for item in local_mentions_for_override
            )
            if (
                role_by_sentence[sentence_id] == "section_context"
                and local_mentions_for_override
                and not has_target_for_override
            ):
                role_by_sentence[sentence_id] = "ambiguous"
            continue

        local_mentions = mentions_by_sentence.get(sentence_id, [])
        has_target = any(
            _taxon_matches_target(
                mention_name=item.normalized_name,
                mention_level=item.taxon_level,
                target_name=target_taxon,
                target_level=taxon_level,
            )
            for item in local_mentions
        )
        has_other_taxon = bool(local_mentions) and not has_target
        same_direct_section = result.sentence.section in direct_sections
        if has_target:
            role_by_sentence[sentence_id] = "comparison" if has_other_taxon else "direct"
            target_mentions_by_sentence[sentence_id] = [
                item.mention_id
                for item in local_mentions
                if _taxon_matches_target(
                    mention_name=item.normalized_name,
                    mention_level=item.taxon_level,
                    target_name=target_taxon,
                    target_level=taxon_level,
                )
            ]
        elif same_direct_section and not has_other_taxon:
            role_by_sentence[sentence_id] = "section_context"
        else:
            ambiguous_unit = _evidence_unit(
                result.sentence,
                role="ambiguous",
                mentions=mentions,
                target_mention_ids=[],
            )
            ambiguous_units.append(ambiguous_unit)

    for sentence_id, role in role_by_sentence.items():
        if role == "ambiguous" and all(
            unit.sentence_id != sentence_id for unit in ambiguous_units
        ):
            ambiguous_units.append(
                _evidence_unit(
                    sentences_by_id[sentence_id],
                    role="ambiguous",
                    mentions=mentions,
                    target_mention_ids=[],
                )
            )

    units = [
        _evidence_unit(
            sentences_by_id[sentence_id],
            role=role,
            mentions=mentions,
            target_mention_ids=target_mentions_by_sentence.get(sentence_id, []),
        )
        for sentence_id, role in role_by_sentence.items()
        if role != "ambiguous"
    ]
    units.sort(key=lambda item: (item.page_no, item.char_start, role_priority[item.role]))
    scored_units: list[EvidenceUnit] = []
    for unit in units:
        score = retrieval_score_by_sentence.get(unit.sentence_id)
        if score is not None:
            unit = unit.model_copy(update={"retrieval_score": score})
        scored_units.append(unit)
    units = scored_units

    return {
        "target_taxon": target_taxon,
        "taxon_level": taxon_level,
        "mention_count": len(target_mentions),
        "unit_count": len(units),
        "units": [unit.model_dump(mode="json") for unit in units],
        "ambiguous_units": [unit.model_dump(mode="json") for unit in ambiguous_units],
    }


def parse_evidence_units(payload: Sequence[dict[str, Any]]) -> list[EvidenceUnit]:
    return [EvidenceUnit.model_validate(item) for item in payload]
