from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .evidence_retrieval import (
    ChunkEvidenceUnit,
    EvidencePack,
    SynonymyHistoryItem,
)
from .schema import ExtractionRequest


STRICT_TAXON_EXTRACTION_PROMPT = r"""TARGET_TAXON:
{{TARGET_TAXON}}

Use this exact verbatim target for record.scientific_name unless a supplied
evidence quote shows a different exact spelling for the same target.

DIRECT_EVIDENCE:
{{DIRECT_EVIDENCE}}

SCOPE_CONTEXT:
{{SCOPE_CONTEXT}}

COMPARISON_EVIDENCE:
{{COMPARISON_EVIDENCE}}

SYNONYMY_AND_HISTORY:
{{SYNONYMY_AND_HISTORY}}

OUTPUT_RULES
Extract only information explicitly stated in the supplied evidence. Do not
use external knowledge. Do not infer missing values. Do not summarize.

Return exactly this JSON shape. Do not add fields. Do not output Markdown,
explanations, comments, confidence scores, or extra keys.

{
  "record": {
    "scientific_name": "string | null",
    "taxon_level": "genus | subgenus | species | subspecies | variety | form | open_nomenclature | null",
    "taxonomic_classification": {
      "superphylum": "string | null",
      "phylum": "string | null",
      "subphylum": "string | null",
      "infraphylum": "string | null",
      "superclass": "string | null",
      "class": "string | null",
      "subclass": "string | null",
      "infraclass": "string | null",
      "superorder": "string | null",
      "order": "string | null",
      "suborder": "string | null",
      "infraorder": "string | null",
      "parvorder": "string | null",
      "superfamily": "string | null",
      "family": "string | null",
      "subfamily": "string | null",
      "tribe": "string | null",
      "subtribe": "string | null",
      "genus": "string | null",
      "subgenus": "string | null",
      "species": "string | null"
    },
    "synonymy": ["string"] | null,
    "descriptions": {
      "type_species": ["string"] | null,
      "type_material": ["string"] | null,
      "type_locality": ["string"] | null,
      "type_horizon": ["string"] | null,
      "etymology": ["string"] | null,
      "material": ["string"] | null,
      "diagnosis": ["string"] | null,
      "comparisons": ["string"] | null,
      "description": ["string"] | null,
      "remarks": ["string"] | null,
      "dimensions": ["string"] | null,
      "occurrence": ["string"] | null,
      "internal_morphology": ["string"] | null,
      "shell_microstructure": ["string"] | null,
      "stratigraphic_and_geographic_range": ["string"] | null
    }
  },
  "evidence": {
    "<record field path>": [
      {
        "chunk_id": "string",
        "unit_id": "string",
        "quote": "string"
      }
    ]
  }
}

Field rules:
1. Use only the supplied evidence.
2. Every non-null record field must have at least one evidence citation.
3. quote must be copied verbatim from the cited evidence. Never paraphrase,
   shorten, translate, or reconstruct it.
4. COMPARISON_EVIDENCE may be used only for record.descriptions.comparisons or
   another field that explicitly states a relationship between target taxa.
5. SYNONYMY_AND_HISTORY may be used only for record.synonymy or an explicit
   nomenclatural-history field.
6. SCOPE_CONTEXT may be used only when the evidence clearly belongs to
   TARGET_TAXON.
7. Set a field to null when attribution is not clear, the information is
   absent, or the evidence belongs only to another taxon.
8. Do not place evidence citations for null fields.
9. Preserve taxon names, uncertainty markers, abbreviations, author-year text,
   punctuation, units, and source order.

Taxon rules:
1. record.scientific_name preserves the original taxon mention, including
   markers such as sp., cf., aff., ?, sensu, s.l., s.s., var., subsp.,
   subgenus in parentheses, abbreviated genus names, and author-year text when
   present in the source mention.
2. taxon_level is one of genus, subgenus, species, subspecies, variety, form,
   or open_nomenclature. Use open_nomenclature for sp., cf., aff., or a
   comparable open nomenclature marker.
3. taxonomic_classification contains only ranks explicitly stated in the
   evidence. Use the JSON key class for the class rank.
4. synonymy items are explicit synonymy or nomenclatural-history statements
   from SYNONYMY_AND_HISTORY. Preserve their source order and exact wording.
5. descriptions arrays contain separate source facts. Do not merge independent
   facts. Set the field to null when no source text supports it.
"""


def format_evidence_units(
    units: Sequence[ChunkEvidenceUnit],
    *,
    synonymy_items: Sequence[SynonymyHistoryItem] = (),
) -> str:
    """把 evidence pack 的三个检索分区和 synonymy/history 格式化为 prompt。"""

    return "\n\n".join(
        (
            "DIRECT_EVIDENCE:\n"
            + _format_role_units(units, roles=("direct",)),
            "SCOPE_CONTEXT:\n"
            + _format_role_units(units, roles=("scope_context",)),
            "COMPARISON_EVIDENCE:\n"
            + _format_role_units(units, roles=("comparison",)),
            "SYNONYMY_AND_HISTORY:\n"
            + _format_synonymy_items(synonymy_items),
        )
    )


def build_strict_taxon_extraction_prompt(
    request: ExtractionRequest,
    *,
    evidence_pack: EvidencePack | None = None,
    units: Sequence[ChunkEvidenceUnit] | None = None,
    synonymy_items: Sequence[SynonymyHistoryItem] = (),
    target_verbatim_name: str | None = None,
) -> str:
    """构造最终抽取 prompt。"""

    if evidence_pack is not None and units is not None:
        raise ValueError("evidence_pack and units cannot both be provided")

    if evidence_pack is not None:
        units = (
            *evidence_pack.direct_evidence,
            *evidence_pack.scope_context,
            *evidence_pack.comparison_evidence,
        )
        synonymy_items = evidence_pack.synonymy_and_history
        target_verbatim_name = evidence_pack.target_verbatim_name

    if units is None:
        units = ()
    if not request.target_taxon.strip():
        raise ValueError("target_taxon must not be empty")

    unit_document_ids = {unit.document_id for unit in units}
    if unit_document_ids - {request.document_id}:
        raise ValueError("contexts must belong to the requested document_id")

    target_taxon = (
        target_verbatim_name.strip()
        if target_verbatim_name is not None and target_verbatim_name.strip()
        else request.target_taxon
    )
    return (
        STRICT_TAXON_EXTRACTION_PROMPT.replace(
            "{{TARGET_TAXON}}",
            target_taxon,
        )
        .replace(
            "{{DIRECT_EVIDENCE}}",
            _format_role_units(units, roles=("direct",)),
        )
        .replace(
            "{{SCOPE_CONTEXT}}",
            _format_role_units(units, roles=("scope_context",)),
        )
        .replace(
            "{{COMPARISON_EVIDENCE}}",
            _format_role_units(units, roles=("comparison",)),
        )
        .replace(
            "{{SYNONYMY_AND_HISTORY}}",
            _format_synonymy_items(synonymy_items),
        )
    )


def _format_role_units(
    units: Sequence[Any],
    *,
    roles: tuple[str, ...],
) -> str:
    selected = [unit for unit in units if unit.role in roles]
    if not selected:
        return "(no units)"

    sections = []
    for number, unit in enumerate(selected, start=1):
        block_type = getattr(unit, "block_type", "")
        matched_field = getattr(unit, "matched_field", None)
        matched_label = getattr(unit, "matched_label", None)
        retrieval_score = getattr(unit, "retrieval_score", None)
        fields = [
            f"{number}.",
            f"unit_id: {unit.unit_id}",
            f"chunk_id: {unit.chunk_id}",
        ]
        if block_type:
            fields.append(f"block_type: {block_type}")
        fields.append(f"page_no: {unit.page_no}")
        fields.append(f"section: {unit.section or '(none)'}")
        if matched_field:
            fields.append(f"matched_field: {matched_field}")
        if matched_label:
            fields.append(f"matched_label: {matched_label}")
        if retrieval_score is not None:
            fields.append(f"retrieval_score: {retrieval_score}")
        fields.append(f"text: {unit.text}")
        sections.append("\n".join(fields))
    return "\n\n".join(sections)


def _format_synonymy_items(
    items: Sequence[SynonymyHistoryItem],
) -> str:
    if not items:
        return "(no items)"

    sections = []
    for number, item in enumerate(items, start=1):
        sections.append(
            "\n".join(
                (
                    f"{number}.",
                    f"item_id: {item.item_id}",
                    f"owner_scientific_name: {item.owner_scientific_name}",
                    f"owner_verbatim_name: {item.owner_verbatim_name}",
                    f"chunk_id: {item.chunk_id}",
                    f"char_start: {item.char_start}",
                    f"char_end: {item.char_end}",
                    f"text: {item.verbatim_text}",
                )
            )
        )
    return "\n\n".join(sections)
