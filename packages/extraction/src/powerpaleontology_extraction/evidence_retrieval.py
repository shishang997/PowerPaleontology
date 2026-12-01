"""Scope 内证据检索与分区。

检索只在单个 scope 的 chunk 集合内进行，禁止跨 scope、跨目标或跨正文区间：

- ``DIRECT_EVIDENCE``：scope 内先做字段标签匹配，只扫描 heading 和 text
  chunk，heading 只允许命中文本首部，text 只允许命中自然句首部；匹配大小写
  不敏感，``matched_label`` 保留原文写法；不可强制生成，无命中是合法状态；
- ``SCOPE_CONTEXT``：没有直接证据的字段用 BM25 + 向量相似度混合检索补充，
  记录 ``retrieval_score``；检索也没有可用结果时字段保持空状态；
- ``COMPARISON_EVIDENCE``：chunk 内存在两个以上不同目标 mention，或其他目标
  的非 anchor mention 落入本 scope 时记录；
- ``SYNONYMY_AND_HISTORY``：不参与检索，按 owner 注入识别阶段保存的原文；
- 内部角色只有 ``direct``、``scope_context``、``comparison``，不使用
  ``AMBIGUOUS_CONTEXT`` 或 ``taxon_fallback``，不使用 ChunkReranker；
- 分区顺序固定为 direct → scope_context → comparison，区内部按 chunk 阅读
  顺序排序。
"""
from __future__ import annotations

import functools
import math
import re
from collections.abc import Mapping, Sequence
from hashlib import sha256
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from powerpaleontology_core import BBox, Chunk, ChunkPageSpan
from powerpaleontology_embedding_adapter import EmbeddingAdapter
from powerpaleontology_retrieval import (
    BM25LexicalRetriever,
    LexicalDocument,
    RetrievalRequest,
)

from .mention_location import MentionLocation, split_natural_sentences
from .schema import DESCRIPTION_FIELDS, TAXONOMIC_RANKS
from .taxon_recognition import SynonymyHistoryItem, TaxonRecognition
from .taxon_scope import TaxonScope


ChunkEvidenceRole = Literal["direct", "scope_context", "comparison"]

DESCRIPTION_LABEL_ALIASES: dict[str, tuple[str, ...]] = {
    "type_species": ("type species",),
    "type_material": ("type material",),
    "type_locality": ("type locality",),
    "type_horizon": ("type horizon", "type level"),
    "etymology": ("etymology",),
    "material": ("material", "materials"),
    "diagnosis": ("diagnosis", "diagnoses"),
    "comparisons": ("comparison", "comparisons"),
    "description": (
        "description",
        "descriptive remarks",
        "description and remarks",
        "descriptions",
        "systematic description",
    ),
    "remarks": ("remarks", "remark", "discussion"),
    "dimensions": ("dimensions", "measurements"),
    "occurrence": (
        "occurrence",
        "occurrence and age",
        "occurrences",
        "distribution",
    ),
    "internal_morphology": ("internal morphology", "interior", "interiors"),
    "shell_microstructure": ("shell microstructure", "microstructure"),
    "stratigraphic_and_geographic_range": (
        "stratigraphic and geographic range",
        "stratigraphic range",
        "geographic range",
        "temporal range",
    ),
}

FIELD_KEYWORD_LEXICON: dict[str, tuple[str, ...]] = {
    "type_species": (
        "type species",
        "genotype species",
        "type by monotypy",
        "type by original designation",
    ),
    "type_material": (
        "type material",
        "holotype",
        "paratype",
        "lectotype",
        "neotype",
        "syntype",
        "paralectotype",
        "type series",
    ),
    "type_locality": (
        "type locality",
        "locus typicus",
        "collected from the type",
    ),
    "type_horizon": (
        "type horizon",
        "type level",
        "type stratigraphic horizon",
    ),
    "etymology": (
        "etymology",
        "etymologically",
        "name refers to",
        "named after",
        "named for",
        "the name is derived",
    ),
    "material": (
        "material",
        "specimen",
        "specimens",
        "rubber cast",
        "rubber casts",
        "external mould",
        "external moulds",
        "external mold",
        "external molds",
        "internal mould",
        "internal moulds",
        "internal mold",
        "internal molds",
        "sample",
        "samples",
    ),
    "diagnosis": (
        "diagnosis",
        "diagnosed",
        "diagnostic",
        "distinguished",
        "distinguishable",
    ),
    "comparisons": (
        "comparison",
        "comparisons",
        "compared",
        "similar to",
        "resembles",
        "resembling",
        "differs from",
        "distinguished from",
        "closely related to",
    ),
    "description": (
        "description",
        "described",
        "describes",
        "shell",
        "shells",
        "outline",
        "ornamentation",
        "ornament",
        "rib",
        "ribs",
        "ribbing",
        "growth lines",
        "hinge",
        "hinge line",
        "umbone",
        "umbones",
        "beak",
        "beaks",
        "surface",
        "shape",
    ),
    "remarks": ("remarks", "remark", "note", "notes", "discussed"),
    "dimensions": (
        "dimension",
        "dimensions",
        "measured",
        "measurement",
        "measurements",
        "length",
        "height",
        "width",
        "thickness",
        "convexity",
        "mm",
    ),
    "occurrence": (
        "occurrence",
        "occurs",
        "occurred",
        "reported",
        "recorded",
        "found",
        "locality",
        "localities",
        "formation",
        "bed",
        "stratigraphic range",
        "geographic range",
        "distribution",
        "province",
    ),
    "internal_morphology": (
        "internal morphology",
        "interior",
        "interiors",
        "muscle",
        "muscle scar",
        "muscle scars",
        "adductor",
        "pallial",
        "dental",
        "dentition",
        "hinge teeth",
        "ligament",
    ),
    "shell_microstructure": (
        "shell microstructure",
        "microstructure",
        "prismatic",
        "nacreous",
        "crossed lamellar",
        "inner layer",
        "outer layer",
    ),
    "stratigraphic_and_geographic_range": (
        "stratigraphic and geographic range",
        "stratigraphic range",
        "geographic range",
        "temporal range",
        "age range",
        "stage",
        "stages",
        "epoch",
        "series",
    ),
}

_WORD_PATTERN = re.compile(r"[a-z0-9]+")


class ChunkEvidenceUnit(BaseModel):
    """scope 内一个可溯源的证据单元。"""

    model_config = ConfigDict(frozen=True)

    unit_id: str
    document_id: str
    scope_id: str
    target_scientific_name: str
    chunk_id: str
    chunk_seq: int
    block_type: str
    section: str | None
    page_no: int
    bbox: BBox | None = None
    page_spans: list[ChunkPageSpan] = Field(default_factory=list)
    text: str
    char_start: int
    char_end: int
    role: ChunkEvidenceRole
    matched_field: str | None = None
    matched_label: str | None = None
    retrieval_score: float | None = None
    other_taxon_names: tuple[str, ...] = ()
    mention_ids: tuple[str, ...] = ()
    mention_char_spans: tuple[tuple[int, int], ...] = ()


class EvidencePack(BaseModel):
    """一个目标名称的五区 prompt 输入。"""

    model_config = ConfigDict(frozen=True)

    document_id: str
    scope_id: str
    target_verbatim_name: str
    target_scientific_name: str
    direct_evidence: tuple[ChunkEvidenceUnit, ...]
    scope_context: tuple[ChunkEvidenceUnit, ...]
    comparison_evidence: tuple[ChunkEvidenceUnit, ...]
    synonymy_and_history: tuple[SynonymyHistoryItem, ...]

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def _stable_id(prefix: str, value: str) -> str:
    digest = sha256(value.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}-{digest}"


def _normalize(text: str) -> str:
    return " ".join(_WORD_PATTERN.findall(text.casefold()))


def _contains_word_phrase(normalized_text: str, phrase: str) -> bool:
    normalized_phrase = _normalize(phrase)
    return bool(normalized_phrase) and normalized_phrase in normalized_text


@functools.lru_cache(maxsize=None)
def _label_pattern(label: str) -> re.Pattern[str]:
    body = r"\s+".join(re.escape(part) for part in label.split())
    return re.compile(rf"^\s*{body}\b", re.IGNORECASE)


def _match_head_label(
    text: str,
    labels: Sequence[str],
) -> str | None:
    """在文本首部匹配标签，返回原文命中的标签。"""

    ordered_labels = sorted(
        labels,
        key=lambda label: len(label.split()),
        reverse=True,
    )
    for label in ordered_labels:
        match = _label_pattern(label).match(text)
        if match:
            return match.group(0).strip()
    return None


def _cosine_similarity(
    left: Sequence[float],
    right: Sequence[float],
) -> float:
    if not left or not right:
        return 0.0

    dot_product = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    if left_norm == 0 or right_norm == 0:
        return 0.0
    return dot_product / (left_norm * right_norm)


class ScopeEvidenceRetriever:
    """在单个 scope 内执行标签匹配与混合检索，组装五区 evidence pack。"""

    def __init__(
        self,
        *,
        embedding_adapter: EmbeddingAdapter | None = None,
        rrf_k: int = 60,
        field_top_k: int = 6,
    ) -> None:
        missing_definitions = set(DESCRIPTION_FIELDS) - set(
            DESCRIPTION_LABEL_ALIASES
        )
        if missing_definitions:
            raise ValueError(
                "DESCRIPTION_FIELDS missing label definitions: "
                + ", ".join(sorted(missing_definitions))
            )
        if rrf_k <= 0:
            raise ValueError("rrf_k must be greater than 0")
        if field_top_k <= 0:
            raise ValueError("field_top_k must be greater than 0")

        self.embedding_adapter = embedding_adapter
        self.rrf_k = rrf_k
        self.field_top_k = field_top_k

    def build_evidence_pack(
        self,
        *,
        scope: TaxonScope,
        location: MentionLocation,
        chunk_items: Sequence[Mapping[str, Any]],
        recognition: TaxonRecognition,
    ) -> EvidencePack:
        """为一个 scope 组装 DIRECT/SCOPE_CONTEXT/COMPARISON/SYNONYMY 分区。"""

        chunks_by_id: dict[str, tuple[int, Chunk]] = {
            chunk.chunk_id: (chunk_seq, chunk)
            for chunk_seq, chunk in enumerate(location.chunks)
        }
        scope_chunks: list[tuple[int, Chunk]] = []
        for chunk_id in scope.chunk_ids:
            chunk_record = chunks_by_id.get(chunk_id)
            if chunk_record is None:
                raise ValueError(
                    f"scope references unknown chunk: {chunk_id}"
                )
            scope_chunks.append(chunk_record)

        block_types: dict[str, str] = {}
        for item in chunk_items:
            chunk_id = item.get("chunk_id")
            block_type = item.get("block_type")
            if isinstance(chunk_id, str) and isinstance(block_type, str):
                block_types[chunk_id] = block_type

        mentions_by_chunk: dict[str, list] = {}
        for mention in location.mentions:
            mentions_by_chunk.setdefault(mention.chunk_id, []).append(
                mention
            )

        direct_units = self._direct_evidence_units(
            scope=scope,
            scope_chunks=scope_chunks,
            block_types=block_types,
        )
        scope_context_units = self._scope_context_units(
            scope=scope,
            scope_chunks=scope_chunks,
            block_types=block_types,
            direct_units=direct_units,
        )
        comparison_units = self._comparison_evidence_units(
            scope=scope,
            scope_chunks=scope_chunks,
            block_types=block_types,
            mentions_by_chunk=mentions_by_chunk,
        )
        synonymy_items = [
            item
            for item in recognition.synonymy_and_history
            if item.owner_scientific_name == scope.target_scientific_name
        ]

        return EvidencePack(
            document_id=scope.document_id,
            scope_id=scope.scope_id,
            target_verbatim_name=scope.target_verbatim_name,
            target_scientific_name=scope.target_scientific_name,
            direct_evidence=tuple(direct_units),
            scope_context=tuple(scope_context_units),
            comparison_evidence=tuple(comparison_units),
            synonymy_and_history=tuple(synonymy_items),
        )

    def _direct_evidence_units(
        self,
        *,
        scope: TaxonScope,
        scope_chunks: Sequence[tuple[int, Chunk]],
        block_types: Mapping[str, str],
    ) -> list[ChunkEvidenceUnit]:
        units: list[ChunkEvidenceUnit] = []

        for chunk_seq, chunk in scope_chunks:
            block_type = block_types.get(chunk.chunk_id, "")
            if block_type not in {"heading", "text"}:
                continue

            for field_name in DESCRIPTION_FIELDS:
                hit = self._match_field_head(
                    chunk=chunk,
                    block_type=block_type,
                    labels=DESCRIPTION_LABEL_ALIASES[field_name],
                )
                if hit is None:
                    continue

                units.append(
                    self._build_unit(
                        scope=scope,
                        chunk=chunk,
                        chunk_seq=chunk_seq,
                        block_type=block_type,
                        role="direct",
                        matched_field=field_name,
                        matched_label=hit,
                    )
                )

            for rank in TAXONOMIC_RANKS:
                hit = self._match_field_head(
                    chunk=chunk,
                    block_type=block_type,
                    labels=(rank,),
                )
                if hit is None:
                    continue

                units.append(
                    self._build_unit(
                        scope=scope,
                        chunk=chunk,
                        chunk_seq=chunk_seq,
                        block_type=block_type,
                        role="direct",
                        matched_field=rank,
                        matched_label=hit,
                    )
                )

        units.sort(key=lambda unit: (unit.chunk_seq, unit.unit_id))
        return units

    def _match_field_head(
        self,
        *,
        chunk: Chunk,
        block_type: str,
        labels: Sequence[str],
    ) -> str | None:
        if block_type == "heading":
            return _match_head_label(chunk.text, labels)

        for _, _, sentence_text in split_natural_sentences(chunk.text):
            hit = _match_head_label(sentence_text, labels)
            if hit is not None:
                return hit
        return None

    def _scope_context_units(
        self,
        *,
        scope: TaxonScope,
        scope_chunks: Sequence[tuple[int, Chunk]],
        block_types: Mapping[str, str],
        direct_units: Sequence[ChunkEvidenceUnit],
    ) -> list[ChunkEvidenceUnit]:
        fields_with_direct = {
            unit.matched_field
            for unit in direct_units
            if unit.role == "direct"
        }
        claimed_chunk_ids: set[str] = set()
        units_by_chunk_seq: dict[int, ChunkEvidenceUnit] = {}

        for field_name in DESCRIPTION_FIELDS:
            if field_name in fields_with_direct:
                continue

            query = self._field_query(
                target_scientific_name=scope.target_scientific_name,
                field_name=field_name,
            )
            ranked_chunks = self._hybrid_ranked_chunks(
                scope_chunks=scope_chunks,
                query=query,
            )

            for fused_score, chunk_seq, chunk in ranked_chunks:
                if chunk.chunk_id in claimed_chunk_ids:
                    continue
                if not self._confirms_field(
                    chunk=chunk,
                    field_name=field_name,
                ):
                    continue

                claimed_chunk_ids.add(chunk.chunk_id)
                units_by_chunk_seq[chunk_seq] = self._build_unit(
                    scope=scope,
                    chunk=chunk,
                    chunk_seq=chunk_seq,
                    block_type=block_types.get(chunk.chunk_id, ""),
                    role="scope_context",
                    matched_field=field_name,
                    matched_label=None,
                    retrieval_score=fused_score,
                )

        return [
            units_by_chunk_seq[chunk_seq]
            for chunk_seq in sorted(units_by_chunk_seq)
        ]

    def _field_query(
        self,
        *,
        target_scientific_name: str,
        field_name: str,
    ) -> str:
        keywords = FIELD_KEYWORD_LEXICON.get(field_name, (field_name,))
        joined_keywords = " ".join(keywords[:10])
        return (
            f"{target_scientific_name}; "
            f"{field_name.replace('_', ' ')}; {joined_keywords}"
        )

    def _hybrid_ranked_chunks(
        self,
        *,
        scope_chunks: Sequence[tuple[int, Chunk]],
        query: str,
    ) -> list[tuple[float, int, Chunk]]:
        if not scope_chunks:
            return []

        limit = min(self.field_top_k, len(scope_chunks))
        lexical_ranking = self._lexical_ranking(
            scope_chunks=scope_chunks,
            query=query,
            limit=limit,
        )
        semantic_ranking = self._semantic_ranking(
            scope_chunks=scope_chunks,
            query=query,
            limit=limit,
        )

        fusion_scores: dict[int, float] = {}
        for ranking in (lexical_ranking, semantic_ranking):
            for rank, (chunk_seq, chunk) in enumerate(ranking, start=1):
                fusion_scores[chunk_seq] = fusion_scores.get(
                    chunk_seq,
                    0.0,
                ) + 1 / (self.rrf_k + rank)

        chunks_by_seq = dict(scope_chunks)
        fused_ranking = sorted(
            fusion_scores,
            key=lambda chunk_seq: (-fusion_scores[chunk_seq], chunk_seq),
        )
        return [
            (fusion_scores[chunk_seq], chunk_seq, chunks_by_seq[chunk_seq])
            for chunk_seq in fused_ranking
        ]

    def _lexical_ranking(
        self,
        *,
        scope_chunks: Sequence[tuple[int, Chunk]],
        query: str,
        limit: int,
    ) -> list[tuple[int, Chunk]]:
        documents = [
            LexicalDocument(
                chunk_id=chunk.chunk_id,
                document_id=chunk.document_id,
                page_no=chunk.page_no,
                block_ids=tuple(chunk.block_ids),
                section=chunk.section,
                text="\n\n".join(
                    text for text in (chunk.section, chunk.text) if text
                ),
                embedding_model="chunk-lexical",
                metadata={},
                bbox=chunk.bbox,
                page_spans=list(chunk.page_spans),
            )
            for _, chunk in scope_chunks
        ]
        retriever = BM25LexicalRetriever(documents=documents)
        results = retriever.retrieve(
            RetrievalRequest(query=query, limit=limit)
        )
        chunks_by_id = {
            chunk.chunk_id: (chunk_seq, chunk)
            for chunk_seq, chunk in scope_chunks
        }
        ranked_chunks: list[tuple[int, Chunk]] = []
        for result in results:
            ranked_chunk = chunks_by_id.get(result.chunk_id)
            if ranked_chunk is not None:
                ranked_chunks.append(ranked_chunk)
        return ranked_chunks

    def _semantic_ranking(
        self,
        *,
        scope_chunks: Sequence[tuple[int, Chunk]],
        query: str,
        limit: int,
    ) -> list[tuple[int, Chunk]]:
        if self.embedding_adapter is None:
            return []

        embeddable = [
            (chunk_seq, chunk)
            for chunk_seq, chunk in scope_chunks
            if chunk.text.strip()
        ]
        if not embeddable:
            return []

        chunk_vectors = self.embedding_adapter.embed_texts(
            [chunk.text for _, chunk in embeddable]
        )
        query_vectors = self.embedding_adapter.embed_texts([query])
        if not query_vectors:
            return []
        query_vector = query_vectors[0]

        scored: list[tuple[float, int, Chunk]] = []
        for (chunk_seq, chunk), vector in zip(
            embeddable,
            chunk_vectors,
            strict=True,
        ):
            if len(vector) != len(query_vector):
                raise ValueError(
                    "embedding dimension changed during retrieval"
                )
            similarity = _cosine_similarity(query_vector, vector)
            if similarity > 0:
                scored.append((similarity, chunk_seq, chunk))

        scored.sort(
            key=lambda item: (-item[0], item[1], item[2].chunk_id)
        )
        return [
            (chunk_seq, chunk)
            for _, chunk_seq, chunk in scored[:limit]
        ]

    def _confirms_field(
        self,
        *,
        chunk: Chunk,
        field_name: str,
    ) -> bool:
        normalized_text = _normalize(chunk.text)
        normalized_section = _normalize(chunk.section or "")
        keywords = FIELD_KEYWORD_LEXICON.get(field_name, ())
        aliases = DESCRIPTION_LABEL_ALIASES.get(field_name, ())

        keyword_hit = any(
            _contains_word_phrase(normalized_text, keyword)
            for keyword in keywords
        )
        alias_hit = any(
            _contains_word_phrase(normalized_text, alias)
            or _contains_word_phrase(normalized_section, alias)
            for alias in aliases
        )
        return keyword_hit or alias_hit

    def _comparison_evidence_units(
        self,
        *,
        scope: TaxonScope,
        scope_chunks: Sequence[tuple[int, Chunk]],
        block_types: Mapping[str, str],
        mentions_by_chunk: Mapping[str, Sequence[Any]],
    ) -> list[ChunkEvidenceUnit]:
        units: list[ChunkEvidenceUnit] = []

        for chunk_seq, chunk in scope_chunks:
            local_mentions = mentions_by_chunk.get(chunk.chunk_id, ())
            other_mentions = [
                mention
                for mention in local_mentions
                if mention.scientific_name != scope.target_scientific_name
            ]
            if not other_mentions:
                continue

            units.append(
                self._build_unit(
                    scope=scope,
                    chunk=chunk,
                    chunk_seq=chunk_seq,
                    block_type=block_types.get(chunk.chunk_id, ""),
                    role="comparison",
                    matched_field=None,
                    matched_label=None,
                    other_taxon_names=tuple(
                        sorted(
                            {
                                mention.scientific_name
                                for mention in other_mentions
                            },
                            key=str.casefold,
                        )
                    ),
                    mention_ids=tuple(
                        mention.mention_id for mention in other_mentions
                    ),
                    mention_char_spans=tuple(
                        (mention.char_start, mention.char_end)
                        for mention in other_mentions
                    ),
                )
            )

        units.sort(key=lambda unit: (unit.chunk_seq, unit.unit_id))
        return units

    def _build_unit(
        self,
        *,
        scope: TaxonScope,
        chunk: Chunk,
        chunk_seq: int,
        block_type: str,
        role: ChunkEvidenceRole,
        matched_field: str | None,
        matched_label: str | None,
        retrieval_score: float | None = None,
        other_taxon_names: tuple[str, ...] = (),
        mention_ids: tuple[str, ...] = (),
        mention_char_spans: tuple[tuple[int, int], ...] = (),
    ) -> ChunkEvidenceUnit:
        return ChunkEvidenceUnit(
            unit_id=_stable_id(
                "unit",
                "|".join(
                    (
                        scope.document_id,
                        scope.scope_id,
                        scope.target_scientific_name.casefold(),
                        chunk.chunk_id,
                        role,
                        matched_field or "",
                    )
                ),
            ),
            document_id=scope.document_id,
            scope_id=scope.scope_id,
            target_scientific_name=scope.target_scientific_name,
            chunk_id=chunk.chunk_id,
            chunk_seq=chunk_seq,
            block_type=block_type,
            section=chunk.section,
            page_no=chunk.page_no,
            bbox=chunk.bbox,
            page_spans=list(chunk.page_spans),
            text=chunk.text,
            char_start=0,
            char_end=len(chunk.text),
            role=role,
            matched_field=matched_field,
            matched_label=matched_label,
            retrieval_score=retrieval_score,
            other_taxon_names=other_taxon_names,
            mention_ids=mention_ids,
            mention_char_spans=mention_char_spans,
        )
