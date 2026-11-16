from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
for package_name in ("storage",):
    package_src = ROOT / "packages" / package_name / "src"
    if package_src.is_dir():
        sys.path.insert(0, str(package_src))

from powerpaleontology_storage import ChromaVectorStore, StorageConfig


DEFAULT_DICTIONARY = Path(
    "D:/.science/scraping/bivalve/name_dict/pbdb_taxon_dictionary.csv"
)
DEFAULT_GSS = Path(
    "D:/.science/scraping/bivalve/name_dict/pbdb_genus_subgenus_species.csv"
)

MAX_DICTIONARY_TOKENS = 6
TOKEN_PATTERN = re.compile(r"[A-Za-z][A-Za-z-]*")
GENUS_TOKEN = r"(?:[A-Z][A-Za-z-]+|[A-Z][A-Z-]+)"
EPITHET_TOKEN = r"(?:[a-z][A-Za-z-]*|[A-Z][a-z][A-Za-z-]*|[A-Z][A-Z-]*)"
QUALIFIER_TOKEN = r"(?:cf|aff|ex\s+gr)"

SPECIES_TITLE_PATTERN = re.compile(
    rf"(?<![A-Za-z])(?P<genus>{GENUS_TOKEN})"
    rf"(?:\s*\(\s*(?P<subgenus>{GENUS_TOKEN})\??\s*\))?"
    rf"\s+(?:(?P<qualifier>{QUALIFIER_TOKEN})\.?\s+)?"
    rf"(?P<epithet>{EPITHET_TOKEN})\b"
    rf"(?:\s+(?P<marker>sp)\.?)?"
)

GENUS_SP_PATTERN = re.compile(
    rf"(?<![A-Za-z])(?P<genus>{GENUS_TOKEN})\s+(?P<marker>sp)\.?"
)


@dataclass(frozen=True)
class LocalTaxon:
    name: str
    rank: str


@dataclass(frozen=True)
class TaxonMention:
    document_id: str
    chunk_id: str
    page_no: int
    section: str | None
    raw_name: str
    normalized_name: str
    taxon_level: str
    rank_source: str
    start: int
    end: int
    quote: str
    quote_context: str
    block_ids: tuple[str, ...]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Discover candidate taxa from chunks stored in the "
            "PowerPaleontology Chroma collection."
        )
    )
    parser.add_argument(
        "--persist-dir",
        type=Path,
        default=ROOT / "chroma_data",
        help="Chroma persistent storage directory.",
    )
    parser.add_argument(
        "--collection",
        default="powerpaleontology_chunks",
        help="Chroma collection name.",
    )
    parser.add_argument(
        "--embedding-dimension",
        type=int,
        default=384,
        help=(
            "Embedding dimension recorded by the Chroma collection. "
            "Set this to 1024 for a bge-m3 collection."
        ),
    )
    parser.add_argument(
        "--document-id",
        default=None,
        help="Limit discovery to one document_id. Omit to scan all documents.",
    )
    parser.add_argument(
        "--dictionary",
        type=Path,
        default=DEFAULT_DICTIONARY,
        help="PBDB name/rank dictionary CSV.",
    )
    parser.add_argument(
        "--gss",
        type=Path,
        default=DEFAULT_GSS,
        help="PBDB genus/subgenus/species relationship CSV.",
    )
    parser.add_argument(
        "--allow-unknown-genus",
        action="store_true",
        help=(
            "Keep Latin-pattern species candidates even when the genus is "
            "not present in the local PBDB dictionary."
        ),
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Write the discovery report to this JSON file.",
    )
    return parser


def normalize_dictionary_key(value: str) -> str:
    tokens = TOKEN_PATTERN.findall(value)
    return " ".join(token.casefold() for token in tokens if token)


def clean_token(value: str) -> str:
    return value.strip(" \t\r\n.,;:!?()[]{}<>\"'`_-?*")


def load_local_dictionary(path: Path) -> dict[str, LocalTaxon]:
    if not path.is_file():
        raise FileNotFoundError(f"PBDB dictionary does not exist: {path}")

    entries: dict[str, LocalTaxon] = {}
    with path.open("r", encoding="utf-8-sig", newline="") as file:
        for row in csv.DictReader(file):
            name = (row.get("name") or "").strip()
            rank = (row.get("rank") or "").strip().casefold()
            key = normalize_dictionary_key(name)
            if not name or not rank or not key:
                continue
            entries.setdefault(key, LocalTaxon(name=name, rank=rank))

    if not entries:
        raise ValueError(f"PBDB dictionary is empty: {path}")
    return entries


def load_gss_relationships(path: Path) -> dict[str, dict[str, set[str]]]:
    if not path.is_file():
        raise FileNotFoundError(f"PBDB GSS table does not exist: {path}")

    relationships: dict[str, dict[str, set[str]]] = defaultdict(
        lambda: {"species": set(), "subgenus": set()}
    )
    with path.open("r", encoding="utf-8-sig", newline="") as file:
        for row in csv.DictReader(file):
            genus = (row.get("genus") or "").strip()
            species = (row.get("species") or "").strip()
            subgenus = (row.get("subgenus") or "").strip()
            if not genus:
                continue

            genus_key = genus.casefold()
            if species:
                relationships[genus_key]["species"].add(species)
            if subgenus:
                relationships[genus_key]["subgenus"].add(subgenus)

    return dict(relationships)


def make_mention(
    *,
    chunk: Any,
    raw_name: str,
    normalized_name: str,
    taxon_level: str,
    rank_source: str,
    start: int,
    end: int,
) -> TaxonMention:
    text = chunk.text or ""
    return TaxonMention(
        document_id=chunk.document_id,
        chunk_id=chunk.chunk_id,
        page_no=chunk.page_no,
        section=chunk.section,
        raw_name=raw_name,
        normalized_name=normalized_name,
        taxon_level=taxon_level,
        rank_source=rank_source,
        start=start,
        end=end,
        quote=text[start:end],
        quote_context=extract_quote_context(text=text, start=start, end=end),
        block_ids=tuple(chunk.block_ids or ()),
    )


def extract_quote_context(text: str, *, start: int, end: int) -> str:
    left = max(text.rfind(".", 0, start), text.rfind("!", 0, start), text.rfind("?", 0, start))
    left = left + 1 if left != -1 else 0

    right_candidates = [
        position for position in (text.find(".", end), text.find("!", end), text.find("?", end))
        if position != -1
    ]
    right = min(right_candidates) + 1 if right_candidates else len(text)
    context = text[left:right].strip()
    if not context:
        context = text[max(0, start - 150) : min(len(text), end + 150)].strip()
    return context


def scan_dictionary(
    text: str,
    dictionary: dict[str, LocalTaxon],
) -> list[tuple[int, int, LocalTaxon]]:
    tokens = list(TOKEN_PATTERN.finditer(text))
    matches: list[tuple[int, int, LocalTaxon]] = []
    token_count = len(tokens)

    for index, first_token in enumerate(tokens):
        for token_length in range(
            min(MAX_DICTIONARY_TOKENS, token_count - index), 0, -1
        ):
            last_token = tokens[index + token_length - 1]
            candidate_tokens = [
                clean_token(token.group())
                for token in tokens[index : index + token_length]
            ]
            candidate_tokens = [token for token in candidate_tokens if token]
            if not candidate_tokens:
                continue

            key = " ".join(token.casefold() for token in candidate_tokens)
            taxon = dictionary.get(key)
            if taxon is not None:
                matches.append((first_token.start(), last_token.end(), taxon))
                break

    return merge_overlaps(matches)


def merge_overlaps(
    matches: list[tuple[int, int, LocalTaxon]],
) -> list[tuple[int, int, LocalTaxon]]:
    merged: list[tuple[int, int, LocalTaxon]] = []
    for start, end, taxon in sorted(matches, key=lambda item: (item[0], -item[1])):
        if merged and start < merged[-1][1]:
            continue
        merged.append((start, end, taxon))
    return merged


def ranges_overlap(
    first: tuple[int, int],
    second: tuple[int, int],
) -> bool:
    return first[0] < second[1] and second[0] < first[1]


def scan_latin_patterns(
    text: str,
    *,
    dictionary: dict[str, LocalTaxon],
    gss: dict[str, dict[str, set[str]]],
    reserved_ranges: list[tuple[int, int]],
    allow_unknown_genus: bool,
) -> list[tuple[int, int, TaxonMentionFields]]:
    matches: list[tuple[int, int, TaxonMentionFields]] = []
    dictionary_genera = {
        entry.name.casefold()
        for entry in dictionary.values()
        if entry.rank == "genus"
    }

    for match in SPECIES_TITLE_PATTERN.finditer(text):
        span = (match.start(), match.end())
        if any(ranges_overlap(span, reserved) for reserved in reserved_ranges):
            continue

        genus = clean_token(match.group("genus"))
        if not genus:
            continue

        genus_key = genus.casefold()
        genus_is_known = genus_key in dictionary_genera
        if not genus_is_known and not allow_unknown_genus:
            continue

        subgenus = clean_token(match.group("subgenus") or "")
        qualifier = clean_token(match.group("qualifier") or "")
        epithet = clean_token(match.group("epithet") or "")
        marker = clean_token(match.group("marker") or "")

        if marker == "sp":
            fields = TaxonMentionFields(
                raw_name=match.group(0).strip(),
                normalized_name=genus,
                taxon_level="genus",
                rank_source="latin_pattern",
            )
            matches.append((span[0], span[1], fields))
            continue

        if not epithet:
            continue

        normalized_species = f"{genus} {epithet}"
        exact_species = epithet in gss.get(genus_key, {}).get("species", set())
        has_special_qualifier = bool(subgenus or qualifier)
        if not exact_species and not has_special_qualifier:
            continue

        if subgenus:
            normalized_species = f"{genus} ({subgenus}) {epithet}"

        raw_name = match.group(0).strip()
        fields = TaxonMentionFields(
            raw_name=raw_name,
            normalized_name=normalized_species,
            taxon_level="species",
            rank_source="latin_pattern",
        )
        matches.append((span[0], span[1], fields))

    for match in GENUS_SP_PATTERN.finditer(text):
        span = (match.start(), match.end())
        if any(ranges_overlap(span, reserved) for reserved in reserved_ranges):
            continue

        genus = clean_token(match.group("genus"))
        if not genus:
            continue

        genus_key = genus.casefold()
        if genus_key not in dictionary_genera and not allow_unknown_genus:
            continue

        fields = TaxonMentionFields(
            raw_name=match.group(0).strip(),
            normalized_name=genus,
            taxon_level="genus",
            rank_source="latin_pattern",
        )
        matches.append((span[0], span[1], fields))

    return merge_overlaps_fields(matches)


@dataclass(frozen=True)
class TaxonMentionFields:
    raw_name: str
    normalized_name: str
    taxon_level: str
    rank_source: str


def merge_overlaps_fields(
    matches: list[tuple[int, int, TaxonMentionFields]],
) -> list[tuple[int, int, TaxonMentionFields]]:
    merged: list[tuple[int, int, TaxonMentionFields]] = []
    for start, end, fields in sorted(matches, key=lambda item: (item[0], -item[1])):
        if merged and start < merged[-1][1]:
            continue
        merged.append((start, end, fields))
    return merged


def discover_taxa(
    chunks: list[Any],
    *,
    dictionary: dict[str, LocalTaxon],
    gss: dict[str, dict[str, set[str]]],
    allow_unknown_genus: bool,
) -> list[TaxonMention]:
    mentions: list[TaxonMention] = []
    for chunk in chunks:
        text = chunk.text or ""
        dictionary_matches = scan_dictionary(text=text, dictionary=dictionary)
        reserved_ranges = [(start, end) for start, end, _ in dictionary_matches]
        latin_matches = scan_latin_patterns(
            text,
            dictionary=dictionary,
            gss=gss,
            reserved_ranges=reserved_ranges,
            allow_unknown_genus=allow_unknown_genus,
        )

        for start, end, taxon in dictionary_matches:
            mentions.append(
                make_mention(
                    chunk=chunk,
                    raw_name=taxon.name,
                    normalized_name=taxon.name,
                    taxon_level=taxon.rank,
                    rank_source="pbdb_dictionary",
                    start=start,
                    end=end,
                )
            )

        for start, end, fields in latin_matches:
            mentions.append(
                make_mention(
                    chunk=chunk,
                    raw_name=fields.raw_name,
                    normalized_name=fields.normalized_name,
                    taxon_level=fields.taxon_level,
                    rank_source=fields.rank_source,
                    start=start,
                    end=end,
                )
            )

    return mentions


def serialize_mention(mention: TaxonMention) -> dict[str, Any]:
    return {
        "document_id": mention.document_id,
        "chunk_id": mention.chunk_id,
        "page_no": mention.page_no,
        "section": mention.section,
        "block_ids": list(mention.block_ids),
        "raw_name": mention.raw_name,
        "normalized_name": mention.normalized_name,
        "taxon_level": mention.taxon_level,
        "rank_source": mention.rank_source,
        "start": mention.start,
        "end": mention.end,
        "quote": mention.quote,
        "quote_context": mention.quote_context,
    }


def group_unique_taxa(mentions: list[TaxonMention]) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str, str], list[TaxonMention]] = defaultdict(list)
    for mention in mentions:
        key = (
            mention.document_id,
            mention.normalized_name.casefold(),
            mention.taxon_level.casefold(),
        )
        grouped[key].append(mention)

    unique_taxa: list[dict[str, Any]] = []
    for (document_id, _, _), group in grouped.items():
        representative = group[0]
        unique_taxa.append(
            {
                "document_id": document_id,
                "normalized_name": representative.normalized_name,
                "taxon_level": representative.taxon_level,
                "mention_count": len(group),
                "rank_sources": sorted({item.rank_source for item in group}),
                "evidence": [serialize_mention(item) for item in group],
            }
        )

    return sorted(
        unique_taxa,
        key=lambda item: (item["document_id"], item["taxon_level"], item["normalized_name"]),
    )


def write_report(report: dict[str, Any], output: Path | None) -> None:
    rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if output is None:
        print(rendered, end="")
        return

    output = output.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(rendered, encoding="utf-8")
    print(f"Report written to: {output}")


def main() -> None:
    args = build_parser().parse_args()
    dictionary = load_local_dictionary(args.dictionary.expanduser().resolve())
    gss = load_gss_relationships(args.gss.expanduser().resolve())

    persist_directory = args.persist_dir.expanduser().resolve()
    storage_config = StorageConfig(
        persist_directory=persist_directory,
        collection_name=args.collection,
        embedding_dimension=args.embedding_dimension,
    )
    where = {"document_id": args.document_id} if args.document_id else None

    with ChromaVectorStore(config=storage_config) as store:
        chunks = store.get_chunks(where=where)

    mentions = discover_taxa(
        chunks=chunks,
        dictionary=dictionary,
        gss=gss,
        allow_unknown_genus=args.allow_unknown_genus,
    )
    unique_taxa = group_unique_taxa(mentions)

    report: dict[str, Any] = {
        "persist_directory": str(persist_directory),
        "collection": storage_config.collection_name,
        "document_id": args.document_id,
        "chunk_count": len(chunks),
        "dictionary_path": str(args.dictionary),
        "dictionary_count": len(dictionary),
        "gss_path": str(args.gss),
        "gss_relationship_count": sum(
            len(values["species"]) for values in gss.values()
        ),
        "mention_count": len(mentions),
        "unique_taxon_count": len(unique_taxa),
        "unique_taxa": unique_taxa,
        "mentions": [serialize_mention(mention) for mention in mentions],
    }
    write_report(report=report, output=args.output)


if __name__ == "__main__":
    main()
