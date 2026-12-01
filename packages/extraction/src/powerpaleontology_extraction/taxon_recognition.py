"""GeoGPT 属种与 synonymy/history 识别。

识别阶段把正文区间的单 block chunk 序列化后交给 GeoGPT，单次完成：

- 找出文献正文中的目标属种名称；
- 返回每个目标名称的原文逐字格式 ``verbatim_name`` 和规范属种名
  ``scientific_name``；
- 目标名称不返回位置；同一个规范目标名合并为一个目标记录；
- 同时识别每个目标名称下的 synonymy/history 文本。

识别结果校验规则：

- ``verbatim_name`` 必须非空；
- ``scientific_name`` 必须非空且用于合并目标记录；
- synonymy/history 的 ``owner_scientific_name`` 必须出现在 targets 中，
  owner 无效时丢弃该 item 并写入 warning；
- 不满足校验的 item 逐条丢弃并写入 warning，不得用模糊匹配修复。
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from hashlib import sha256
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from powerpaleontology_core import BBox, Chunk, ChunkPageSpan, ParsedDocument


class TaxonRecognitionParseError(ValueError):
    """GeoGPT 识别输出无法解析或未通过识别校验。"""


RecognitionTaxonLevel = Literal[
    "genus",
    "species",
    "subspecies",
    "variety",
    "form",
    "open_nomenclature",
]

_RECOGNITION_TAXON_LEVELS = frozenset(
    ("genus", "species", "subspecies", "variety", "form", "open_nomenclature")
)

_CODE_FENCE_PATTERN = re.compile(
    r"^```(?:json)?\s*(?P<json>.*)\s*```$",
    flags=re.IGNORECASE | re.DOTALL,
)


class TaxonMention(BaseModel):
    """目标属种在原文中的精确出现位置。"""

    model_config = ConfigDict(frozen=True)

    mention_id: str
    document_id: str
    chunk_id: str
    chunk_seq: int
    verbatim_name: str
    scientific_name: str
    taxon_level: RecognitionTaxonLevel
    is_anchor: bool
    sentence_text: str
    char_start: int
    char_end: int


class TaxonRecognitionTarget(BaseModel):
    """GeoGPT 识别出的目标记录，不含位置。"""

    model_config = ConfigDict(frozen=True)

    scientific_name: str
    taxon_level: RecognitionTaxonLevel
    verbatim_name: str


class SynonymyHistoryItem(BaseModel):
    """属于某个目标名称的 synonymy/history 原文。"""

    model_config = ConfigDict(frozen=True)

    item_id: str
    owner_scientific_name: str
    owner_verbatim_name: str
    chunk_id: str
    verbatim_text: str
    char_start: int
    char_end: int
    kind: Literal["synonymy_or_history"] = "synonymy_or_history"


class RecognitionWarning(BaseModel):
    """识别结果中被丢弃 item 的可追踪 warning。"""

    model_config = ConfigDict(frozen=True)

    code: str
    message: str


class TaxonRecognition(BaseModel):
    """一次 GeoGPT 识别的结构化结果。"""

    model_config = ConfigDict(frozen=True)

    document_id: str
    targets: tuple[TaxonRecognitionTarget, ...]
    synonymy_and_history: tuple[SynonymyHistoryItem, ...]
    warnings: tuple[RecognitionWarning, ...]

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


_RECOGNITION_PROMPT_HEADER = r"""You are a strict paleontological taxon recognizer.

INPUT
You receive the body chunks of one paper as a JSON array named CHUNKS.
Each item contains: chunk_id, chunk_seq, block_type, text, page_no, bbox,
page_spans.

TASK
In one pass:
1. Find every target taxon name that the paper explicitly describes or treats
   as a study target.
2. Return one target record for each distinct normalized scientific_name.
3. Identify the synonymy and nomenclatural history text of each target taxon.

DEFINITIONS
- verbatim_name: the taxon name exactly as written in the chunk text, copied
  character by character. If an author or year immediately follows the taxon
  name in the chunk text, include it exactly as written. Do not include page
  numbers, plate information, whole sentences, or later synonymy lists.
- scientific_name: the normalized scientific name of the same taxon. It is
  used only for grouping and never contains an author or year.
- A synonymy/history item records old genus names, old combinations, authors,
  page numbers, plate information, or nomenclatural history that belongs to
  one target taxon.
- Synonymy and nomenclatural history lines must never be reported as target
  taxa.

TARGET MERGING RULES
- Return one record for each distinct scientific_name.
- If the same scientific_name appears more than once, merge it into one
  target record. Do not return duplicate scientific_name records.

OWNER RULES
- Each synonymy/history item must have exactly one owner_scientific_name that
  appears in targets[].scientific_name.
- If the owner of a synonymy/history text is unclear, do not output that item.

OUTPUT RULES
- Return exactly one JSON object and nothing else.
- No Markdown. No explanation.

Return this exact top-level shape:

{
  "targets": [
    {
      "verbatim_name": "string",
      "scientific_name": "string",
      "taxon_level": "genus | species | subspecies | variety | form | open_nomenclature"
    }
  ],
  "synonymy_and_history": [
    {
      "owner_scientific_name": "string",
      "chunk_id": "string",
      "verbatim_text": "string",
      "char_start": 0,
      "char_end": 0
    }
  ]
}

EXAMPLES
1. Formal target heading. Chunk text contains:
   Claraia concentrica (Yabe, 1928)
   Report a target with verbatim_name "Claraia concentrica (Yabe, 1928)",
   scientific_name "Claraia concentrica", taxon_level "species".
2. Open nomenclature. Chunk text contains:
   ... specimens referred to Eumorphotis sp. cf. E. multiformis Bittner ...
   Report a target with verbatim_name
   "Eumorphotis sp. cf. E. multiformis Bittner", scientific_name
   "Eumorphotis multiformis", taxon_level "open_nomenclature". Keep
   "sp. cf." exactly as written; never replace the target with the normalized
   name.
3. Synonymy list line. Chunk text contains:
   Pseudomonotis (Claraia) griesbachi var. concentrica Yin, 1930, p. 12,
   pl. 2, figs. 1-3.
   This old genus, old combination, author, page and plate information belongs
   to the synonymy_and_history of its owner taxon. It must not become a new
   target.
4. Historical synonym in the same paragraph. Chunk text contains both
   Pseudomonotis (Claraia) griesbachi var. concentrica and
   Claraia concentrica, and the former is the historical synonym of the
   latter. Report only Claraia concentrica as a target, and put the
   former name into synonymy_and_history owned by Claraia concentrica.

CHUNKS
"""


def _stable_id(prefix: str, value: str) -> str:
    digest = sha256(value.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}-{digest}"


def _bbox_payload(bbox: BBox | None) -> dict[str, float] | None:
    if bbox is None:
        return None
    return {key: float(value) for key, value in asdict(bbox).items()}


def _page_spans_payload(
    page_spans: Sequence[ChunkPageSpan],
) -> list[dict[str, Any]]:
    return [
        {
            "page_no": page_span.page_no,
            "bbox": _bbox_payload(page_span.bbox),
        }
        for page_span in page_spans
    ]


def serialize_taxon_recognition_chunks(
    document: ParsedDocument,
    chunks: Sequence[Chunk],
) -> list[dict[str, Any]]:
    """把正文区间的 chunk 序列化为识别阶段的输入 item。"""

    block_types = {
        block.block_id: block.block_type
        for block in document.blocks
    }

    chunk_items: list[dict[str, Any]] = []
    for chunk_seq, chunk in enumerate(chunks):
        if len(chunk.block_ids) != 1:
            raise ValueError(
                f"chunk {chunk.chunk_id} must reference exactly one block"
            )

        block_type = block_types.get(chunk.block_ids[0])
        if block_type is None:
            raise ValueError(
                f"chunk {chunk.chunk_id} references unknown block: "
                f"{chunk.block_ids[0]}"
            )

        chunk_items.append(
            {
                "chunk_id": chunk.chunk_id,
                "chunk_seq": chunk_seq,
                "block_type": block_type,
                "text": chunk.text,
                "page_no": chunk.page_no,
                "bbox": _bbox_payload(chunk.bbox),
                "page_spans": _page_spans_payload(chunk.page_spans),
            }
        )

    return chunk_items


def build_taxon_recognition_prompt(
    chunk_items: Sequence[Mapping[str, Any]],
) -> str:
    """构建 GeoGPT 识别 prompt。"""

    if not chunk_items:
        raise ValueError("recognition chunk items must not be empty")

    chunks_json = json.dumps(
        list(chunk_items),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return _RECOGNITION_PROMPT_HEADER + chunks_json + "\n"


def extract_taxon_recognition_json_text(raw_response: str) -> str:
    """从模型输出中提取一个顶层 JSON 对象文本。"""

    text = raw_response.strip()
    if not text:
        raise TaxonRecognitionParseError("model response is empty")

    code_fence_match = _CODE_FENCE_PATTERN.fullmatch(text)
    if code_fence_match:
        text = code_fence_match.group("json").strip()

    first_brace = text.find("{")
    last_brace = text.rfind("}")
    if first_brace == -1 or last_brace <= first_brace:
        raise TaxonRecognitionParseError(
            "model response must contain exactly one JSON object"
        )
    return _remove_trailing_commas(text[first_brace : last_brace + 1])


def _remove_trailing_commas(json_text: str) -> str:
    """Remove model-generated trailing commas outside JSON strings."""

    characters: list[str] = []
    in_string = False
    escaped = False
    for index, character in enumerate(json_text):
        if in_string:
            characters.append(character)
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
            continue

        if character == '"':
            in_string = True
            characters.append(character)
            continue

        if character == ",":
            next_index = index + 1
            while next_index < len(json_text) and json_text[next_index].isspace():
                next_index += 1
            if next_index < len(json_text) and json_text[next_index] in "}]":
                continue

        characters.append(character)

    return "".join(characters)


def _chunk_index(
    chunk_items: Sequence[Mapping[str, Any]],
) -> dict[str, tuple[int, str]]:
    chunks_by_id: dict[str, tuple[int, str]] = {}
    for item in chunk_items:
        chunk_id = item.get("chunk_id")
        chunk_seq = item.get("chunk_seq")
        text = item.get("text")
        if not isinstance(chunk_id, str) or not chunk_id:
            raise ValueError("recognition chunk item has no chunk_id")
        if not isinstance(chunk_seq, int) or isinstance(chunk_seq, bool):
            raise ValueError(f"recognition chunk {chunk_id} has no chunk_seq")
        if not isinstance(text, str):
            raise ValueError(f"recognition chunk {chunk_id} has no text")
        if chunk_id in chunks_by_id:
            raise ValueError(f"duplicate recognition chunk_id: {chunk_id}")
        chunks_by_id[chunk_id] = (chunk_seq, text)
    return chunks_by_id


def _integer_field(item: Mapping[str, Any], key: str) -> int | None:
    value = item.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        return None
    return value


def _validated_target(
    item: Any,
) -> tuple[TaxonRecognitionTarget | None, RecognitionWarning | None]:
    if not isinstance(item, Mapping):
        return None, RecognitionWarning(
            code="invalid_target",
            message="target item is not an object",
        )

    verbatim_name = item.get("verbatim_name")
    scientific_name = item.get("scientific_name")
    taxon_level = item.get("taxon_level")

    if not all(
        isinstance(value, str) and value
        for value in (
            verbatim_name,
            scientific_name,
        )
    ):
        return None, RecognitionWarning(
            code="invalid_target",
            message="target item is missing required string fields",
        )
    if taxon_level not in _RECOGNITION_TAXON_LEVELS:
        return None, RecognitionWarning(
            code="invalid_target",
            message=f"target has invalid taxon_level: {taxon_level!r}",
        )

    target = TaxonRecognitionTarget(
        verbatim_name=verbatim_name,
        scientific_name=scientific_name,
        taxon_level=taxon_level,
    )
    return target, None


def _validated_synonymy_item(
    item: Any,
    *,
    document_id: str,
    chunks_by_id: Mapping[str, tuple[int, str]],
    owner_names: Mapping[str, TaxonRecognitionTarget],
) -> tuple[SynonymyHistoryItem | None, RecognitionWarning | None]:
    if not isinstance(item, Mapping):
        return None, RecognitionWarning(
            code="invalid_synonymy_item",
            message="synonymy/history item is not an object",
        )

    owner_scientific_name = item.get("owner_scientific_name")
    chunk_id = item.get("chunk_id")
    verbatim_text = item.get("verbatim_text")
    char_start = _integer_field(item, "char_start")
    char_end = _integer_field(item, "char_end")

    if not all(
        isinstance(value, str) and value
        for value in (owner_scientific_name, chunk_id, verbatim_text)
    ):
        return None, RecognitionWarning(
            code="invalid_synonymy_item",
            message="synonymy/history item is missing required string fields",
        )

    chunk_record = chunks_by_id.get(chunk_id)
    if chunk_record is None:
        return None, RecognitionWarning(
            code="unknown_chunk_id",
            message=f"synonymy/history chunk_id does not exist: {chunk_id}",
        )

    chunk_text = chunk_record[1]
    if (
        char_start is None
        or char_end is None
        or char_start < 0
        or char_end > len(chunk_text)
        or char_start >= char_end
    ):
        return None, RecognitionWarning(
            code="offset_out_of_range",
            message=(
                f"synonymy/history offsets are invalid for chunk {chunk_id}: "
                f"[{char_start}, {char_end})"
            ),
        )
    if chunk_text[char_start:char_end] != verbatim_text:
        return None, RecognitionWarning(
            code="verbatim_mismatch",
            message=(
                f"synonymy/history slice does not match verbatim_text in "
                f"chunk {chunk_id}"
            ),
        )

    owner_mention = owner_names.get(owner_scientific_name)
    if owner_mention is None:
        return None, RecognitionWarning(
            code="invalid_owner",
            message=(
                f"synonymy/history owner is not a recognized target: "
                f"{owner_scientific_name}"
            ),
        )

    synonymy_item = SynonymyHistoryItem(
        item_id=_stable_id(
            "synhistory",
            "|".join(
                (
                    document_id,
                    chunk_id,
                    str(char_start),
                    str(char_end),
                    verbatim_text,
                )
            ),
        ),
        owner_scientific_name=owner_scientific_name,
        owner_verbatim_name=owner_mention.verbatim_name,
        chunk_id=chunk_id,
        verbatim_text=verbatim_text,
        char_start=char_start,
        char_end=char_end,
    )
    return synonymy_item, None


def parse_taxon_recognition(
    raw_response: str,
    *,
    chunk_items: Sequence[Mapping[str, Any]],
    document_id: str,
    source_path: str,
) -> TaxonRecognition:
    """解析 GeoGPT 识别输出，逐条校验并写入 recognition warning。"""

    if not document_id.strip():
        raise ValueError("document_id must not be empty")

    chunks_by_id = _chunk_index(chunk_items)

    json_text = extract_taxon_recognition_json_text(raw_response)
    try:
        payload = json.loads(json_text, strict=False)
    except json.JSONDecodeError as error:
        raise TaxonRecognitionParseError(
            f"model response is not valid JSON: {error.msg}"
        ) from error
    if not isinstance(payload, dict):
        raise TaxonRecognitionParseError(
            "model response must be a JSON object"
        )

    raw_targets = payload.get("targets")
    raw_synonymy_items = payload.get("synonymy_and_history")
    if not isinstance(raw_targets, list):
        raise TaxonRecognitionParseError(
            "model response targets must be a list"
        )
    if not isinstance(raw_synonymy_items, list):
        raise TaxonRecognitionParseError(
            "model response synonymy_and_history must be a list"
        )

    warnings: list[RecognitionWarning] = []
    targets: list[TaxonRecognitionTarget] = []
    targets_by_scientific_name: dict[str, TaxonRecognitionTarget] = {}

    for item in raw_targets:
        target, warning = _validated_target(
            item,
        )
        if warning is not None:
            warnings.append(warning)
            continue
        assert target is not None

        scientific_name_key = " ".join(
            target.scientific_name.casefold().split(),
        )
        existing_target = targets_by_scientific_name.get(
            scientific_name_key,
        )
        if existing_target is not None:
            warnings.append(
                RecognitionWarning(
                    code="duplicate_target_merged",
                    message=(
                        f"duplicate target merged for "
                        f"{existing_target.scientific_name!r}; kept "
                        f"{existing_target.verbatim_name!r}"
                    ),
                )
            )
            continue
        targets_by_scientific_name[scientific_name_key] = target
        targets.append(target)

    synonymy_items: list[SynonymyHistoryItem] = []
    for item in raw_synonymy_items:
        synonymy_item, warning = _validated_synonymy_item(
            item,
            document_id=document_id,
            chunks_by_id=chunks_by_id,
            owner_names=targets_by_scientific_name,
        )
        if warning is not None:
            warnings.append(warning)
            continue
        assert synonymy_item is not None
        synonymy_items.append(synonymy_item)

    if not targets:
        warnings.append(
            RecognitionWarning(
                code="no_target_taxa",
                message=(
                    "No target taxa recognized; inspect source file: "
                    f"{source_path}"
                ),
            )
        )

    return TaxonRecognition(
        document_id=document_id,
        targets=tuple(targets),
        synonymy_and_history=tuple(synonymy_items),
        warnings=tuple(warnings),
    )


_CHUNK_CLASSIFICATION_PROMPT_HEADER = r"""You are locating the part of a research article that formally treats taxa.

TASK
Classify each chunk as either:
- "formal_treatment": a chunk that introduces a taxon with a formal heading, or belongs to a dedicated treatment block such as Type species, Description, Remarks, Material, Occurrence, or Comparison.
- "not_formal_treatment": a chunk that only mentions taxa in an introduction, fossil list, stratigraphy, occurrence note, figure caption, reference, or geological-age discussion.

SCOPE RESTRICTION
Only chunks related to Class Bivalvia (bivalves) are relevant.

- Mark a chunk as "formal_treatment" only if it introduces or describes a taxon
  belonging to Class Bivalvia.
- Treat "Bivalvia", "bivalve", "bivalves", clams, mussels, oysters, scallops,
  cockles, and shipworms as Bivalvia-related.
- Higher-rank headings within Bivalvia, such as subclass, order, family, genus,
  species, subspecies, or open-nomenclature Bivalvia taxa, may be formal.
- If a chunk belongs to the formal treatment of a non-Bivalvia taxon, such as
  Brachiopoda, Gastropoda, Crustacea, Actinopterygii, or any other phylum/class,
  classify it as "not_formal_treatment", even if the text has a formal taxonomic
  heading.
- If a chunk contains formal treatment of a Bivalvia taxon and also mentions
  non-Bivalvia taxa as comparisons, hosts, associated fauna, or historical
  records, classify it as "formal_treatment" because Bivalvia treatment is
  present.

IMPORTANT
- Use the function of the text, not the exact section title.
- The relevant part may be called "Systematic paleontology", "Systematics", "Taxonomy", "Descriptions", or something else.
- A standalone formal taxonomic heading is sufficient to mark formal_treatment.
- Do not mark a chunk formal_treatment merely because a taxon name appears there.

OUTPUT
Return exactly one JSON object and nothing else:
{"chunks":[{"chunk_seq":0,"classification":"formal_treatment|not_formal_treatment"}]}

CHUNKS
"""


_FORMAL_TAXON_PROMPT_HEADER = r"""The following chunks have already been identified as belonging to formal taxonomic treatment areas of the paper.

TASK
Return every distinct formal target taxon represented by these chunks.

RECALL RULES
- Do not omit formal taxonomic headings.
- A standalone heading such as "Genus X Author, year", "X Author sp. nov.",
  "X (Author, year)", "X cf. Y Author, year", "X aff. Y Author, year",
  "?X sp.", "X sp.", or "gen. et sp. indet." is a target candidate.
- Open-nomenclature taxa may be targets even without a binomial heading.
- Do not omit a taxon because the heading is short.
- If uncertain whether a taxon is a target, return it as a candidate.
- Copy verbatim_name exactly from the chunk text; do not normalize or rewrite it.

TARGET DEFINITION
A target taxon is a taxon that this paper formally treats as one of its study taxa.
A taxon is a target if either condition is true:
1. It has a formal taxonomic heading, such as "Genus X Author, year", "X Author sp. nov.", "X (Author, year)", or "X cf. Y Author, year".
2. It has its own dedicated treatment block, even without a binomial heading. Dedicated treatment blocks include Type species, Type material, Etymology, Material, Measurements, Diagnosis, Description, Remarks, Occurrence, Stratigraphic and geographic range.

NON-TARGET DEFINITION
Do not return a taxon only because it appears in one of these places:
- a comparison inside Remarks;
- a synonymy list or old combination;
- an older literature record;
- a figure caption;
- a locality, stratigraphic, or occurrence list;
- a historical introduction or discussion paragraph.


ALLOWED TARGET LEVELS
Return only genus-, species-, subspecies-, variety-, form-, or open-nomenclature-level target taxa.
Do not return Order, Family, Superfamily, or other higher ranks.

VERBATIM FORMAT RULES
- verbatim_name must be the smallest contiguous taxon-name span in the chunk text.
- Do not include adjacent headings, figure captions, page numbers, plate numbers, synonymy/history, or whole paragraphs.
- If a line contains "Genus X Author, year", copy exactly that whole line only.
- If an open-nomenclature taxon is followed by "Figures ...", copy only the taxon name and exclude the figure text.
- Keep "Genus", "sp.", "cf.", author/year, and punctuation exactly.

FEW-SHOT
1. If the text is:
   "Family Aviculopectinidae Meek and Hayden, 1964\nGenus Eumorphotis Bittner, 1901"
   return verbatim_name:
   "Genus Eumorphotis Bittner, 1901"

2. If the text is:
    "Order Venerida Gray, 1854 Superfamily ?Arcticoidea Newton, 1891 Family ?Arcticidae Newton, 1891 Genus ?Arctica Schumacher, 1817"
    return verbatim_name:
    "Genus ?Arctica Schumacher, 1817"
   
3. If the text is:
   "Eumorphotis sp. cf. E. multiformis Bittner\nFigures 3.11-3.13"
   return verbatim_name:
   "Eumorphotis sp. cf. E. multiformis Bittner"

4. If the text is:
   "Genus Claraia Bittner, 1901"
   return verbatim_name:
   "Genus Claraia Bittner, 1901"

5. If the text is:
   "Genus Valamunida Klompmaker and Robins nov."
   return verbatim_name:
   "Genus Valamunida Klompmaker and Robins nov."

6. If the text is:
   "Valamunida haeggi Klompmaker and Robins sp. nov. Figs. 21, 22."
   return verbatim_name:
   "Valamunida haeggi Klompmaker and Robins sp. nov."

7. If the text is:
   "?Tellina sp."
   return verbatim_name:
   "?Tellina sp."

8. If the text is:
   "Galathea spitzbergica n. sp.; Gripp 1927: 33, pl. 7.16,7.17."
   return no target because this is an old synonymic combination.

9. If the text is:
    "Fig. 2. Transverse serial sections of the sellithyrid brachiopod Neoliothyrina nakremi Bitner sp. nov. paratype (ZPAL V.48/9-4) from the upper Paleocene, Basilika Formation, Fossildalen, Spitsbergen, Svalbard. L >20.2 mm. Numbers indicate distance in mm from the tip of the ventral umbo."
    return no target because this is a figure caption.

10. If the text is:
   "Remarks.—Yoldiella philippiana (Nyst, 1843) is the most similar species to Y. spitsbergensis Amano sp. nov."
   return no target for Yoldiella philippiana because it is only a comparison taxon.

11. If the text is:
   "Type species: Malletia chilensis Des Moulins, 1832; Recent, Pacific off Chile."
   return no target because this is the type species citation for another genus treatment.

12. If the text is:
   "The first actinopterygian was described as a fossil bowfin, Pseudamia heintzi, by Lehman (1951)."
   return no target because this is a prior literature record.

13. If the text is:
   "The species clearly does not belong to Inoperna (cf. Hryniewicz et al. 2016), which has external ornament of commarginal corrugations."
   return no target because Inoperna is only used to compare or exclude the current specimen.

OUTPUT
Return exactly one JSON object and nothing else:
{"targets":[{"verbatim_name":"string","scientific_name":"string","taxon_level":"genus|species|subspecies|variety|form|open_nomenclature"}]}

CHUNKS
"""


_TARGET_REVIEW_PROMPT_HEADER = r"""You are reviewing candidate taxa extracted from a paleontological paper.

INPUT
You receive REVIEW_ITEMS as a JSON array.
Each item contains candidate_id, verbatim_name, scientific_name, taxon_level, and occurrences.
Each occurrence contains occurrence_index, focus_chunk_seq, and chunks.

TASK
For each candidate, decide whether the paper formally treats that taxon as one of its study targets.
Use only the provided occurrence contexts. Do not use prior knowledge.

TARGET EVIDENCE
Keep a candidate as formal_target if it has:
- a formal taxonomic heading; or
- its own dedicated treatment block such as Type species, Type material, Etymology, Material, Measurements, Diagnosis, Description, Remarks, Occurrence, or Stratigraphic and geographic range.

REJECT A CANDIDATE as not_target if it appears only as:
- comparison inside another taxon's Remarks;
- synonymy, old combination, or older literature record;
- the type species citation of another target;
- figure caption;
- locality, stratigraphic, or occurrence list;
- a name used only as the subject or object of a sentence without its own formal heading or dedicated treatment.

IMPORTANT
- A candidate's own Remarks can be dedicated treatment.
- If a candidate has a formal heading or dedicated treatment elsewhere, keep it.
- Do not reject a candidate only because it also appears in a comparison sentence.
- If uncertain, return not_target.

OUTPUT
Return exactly one JSON object and nothing else:
{"reviews":[{"candidate_id":"string","verdict":"formal_target|not_target","evidence_role":"formal_heading|dedicated_treatment|comparison|synonymy_or_old_record|type_species_only|figure_caption|incidental_mention|unknown"}]}

REVIEW_ITEMS
"""


def build_target_review_prompt(
    review_items: Sequence[Mapping[str, Any]],
) -> str:
    """Build the stage-three candidate review prompt."""

    if not review_items:
        raise ValueError("target review items must not be empty")

    review_json = json.dumps(
        list(review_items),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return _TARGET_REVIEW_PROMPT_HEADER + review_json + "\n"


def parse_target_review(
    raw_response: str,
    *,
    review_items: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, str], tuple[RecognitionWarning, ...]]:
    """Parse stage-three review output and return candidate verdicts."""

    valid_candidate_ids = {
        item.get("candidate_id")
        for item in review_items
        if isinstance(item, Mapping)
        and isinstance(item.get("candidate_id"), str)
        and item.get("candidate_id")
    }
    valid_verdicts = {"formal_target", "not_target"}
    valid_evidence_roles = {
        "formal_heading",
        "dedicated_treatment",
        "comparison",
        "synonymy_or_old_record",
        "type_species_only",
        "figure_caption",
        "incidental_mention",
        "unknown",
    }

    json_text = extract_taxon_recognition_json_text(raw_response)
    try:
        payload = json.loads(json_text, strict=False)
    except json.JSONDecodeError as error:
        raise TaxonRecognitionParseError(
            f"target review response is not valid JSON: {error.msg}"
        ) from error
    if not isinstance(payload, dict):
        raise TaxonRecognitionParseError(
            "target review response must be a JSON object"
        )

    raw_reviews = payload.get("reviews")
    if not isinstance(raw_reviews, list):
        raise TaxonRecognitionParseError(
            "target review response reviews must be a list"
        )

    verdicts: dict[str, str] = {}
    warnings: list[RecognitionWarning] = []
    seen_candidate_ids: set[str] = set()

    for item in raw_reviews:
        if not isinstance(item, Mapping):
            warnings.append(
                RecognitionWarning(
                    code="stage3_invalid_review",
                    message="target review item is not an object",
                )
            )
            continue

        candidate_id = item.get("candidate_id")
        verdict = item.get("verdict")
        evidence_role = item.get("evidence_role")

        if (
            not isinstance(candidate_id, str)
            or not candidate_id
            or candidate_id not in valid_candidate_ids
        ):
            warnings.append(
                RecognitionWarning(
                    code="stage3_unknown_candidate_id",
                    message=f"unknown target review candidate_id: {candidate_id!r}",
                )
            )
            continue

        if candidate_id in seen_candidate_ids:
            warnings.append(
                RecognitionWarning(
                    code="stage3_invalid_review",
                    message=f"duplicate target review for candidate_id: {candidate_id}",
                )
            )
            continue
        seen_candidate_ids.add(candidate_id)

        if verdict not in valid_verdicts:
            warnings.append(
                RecognitionWarning(
                    code="stage3_invalid_review",
                    message=f"invalid target review verdict for {candidate_id}: {verdict!r}",
                )
            )
            continue

        if evidence_role not in valid_evidence_roles:
            warnings.append(
                RecognitionWarning(
                    code="stage3_invalid_review",
                    message=f"invalid target review evidence_role for {candidate_id}: {evidence_role!r}",
                )
            )

        verdicts[candidate_id] = verdict

    return verdicts, tuple(warnings)



def _recognition_chunk_payload(item: Mapping[str, Any]) -> dict[str, Any]:
    """Serialize the minimum fields used by the two-stage recognition prompts."""

    return {
        "chunk_seq": item.get("chunk_seq"),
        "block_type": item.get("block_type"),
        "section": item.get("section"),
        "text": item.get("text"),
    }


def _build_two_stage_prompt(
    header: str,
    chunk_items: Sequence[Mapping[str, Any]],
) -> str:
    if not chunk_items:
        raise ValueError("two-stage recognition chunk items must not be empty")

    chunks_json = json.dumps(
        [_recognition_chunk_payload(item) for item in chunk_items],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return header + chunks_json + "\n"


def build_chunk_classification_prompt(
    chunk_items: Sequence[Mapping[str, Any]],
) -> str:
    """Build the stage-one formal-treatment classification prompt."""

    return _build_two_stage_prompt(
        _CHUNK_CLASSIFICATION_PROMPT_HEADER,
        chunk_items,
    )


def build_formal_taxon_prompt(
    chunk_items: Sequence[Mapping[str, Any]],
) -> str:
    """Build the stage-two formal target taxon prompt."""

    return _build_two_stage_prompt(
        _FORMAL_TAXON_PROMPT_HEADER,
        chunk_items,
    )


def parse_chunk_classification(
    raw_response: str,
    *,
    chunk_items: Sequence[Mapping[str, Any]],
) -> dict[int, str]:
    """Parse stage-one classifications keyed by input chunk_seq."""

    valid_chunk_seqs = {
        item["chunk_seq"]
        for item in chunk_items
        if isinstance(item.get("chunk_seq"), int)
        and not isinstance(item.get("chunk_seq"), bool)
    }

    json_text = extract_taxon_recognition_json_text(raw_response)
    try:
        payload = json.loads(json_text, strict=False)
    except json.JSONDecodeError as error:
        raise TaxonRecognitionParseError(
            f"classification response is not valid JSON: {error.msg}"
        ) from error
    if not isinstance(payload, dict):
        raise TaxonRecognitionParseError(
            "classification response must be a JSON object"
        )

    raw_chunks = payload.get("chunks")
    if not isinstance(raw_chunks, list):
        raise TaxonRecognitionParseError(
            "classification response chunks must be a list"
        )

    classifications: dict[int, str] = {}
    for item in raw_chunks:
        if not isinstance(item, Mapping):
            continue
        chunk_seq = item.get("chunk_seq")
        classification = item.get("classification")
        if (
            not isinstance(chunk_seq, int)
            or isinstance(chunk_seq, bool)
            or chunk_seq not in valid_chunk_seqs
        ):
            continue
        if classification not in {"formal_treatment", "not_formal_treatment"}:
            continue
        classifications[chunk_seq] = classification

    missing_chunk_seqs = valid_chunk_seqs - classifications.keys()
    if missing_chunk_seqs:
        raise TaxonRecognitionParseError(
            "classification response is missing chunk_seq values: "
            + ", ".join(str(chunk_seq) for chunk_seq in sorted(missing_chunk_seqs))
        )
    return classifications
