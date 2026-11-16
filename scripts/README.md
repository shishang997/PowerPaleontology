# scripts

Contains operational utilities for batch ingestion, database migration, vector index
rebuilding, evaluation, and result export.

`run_extraction.py` extracts taxon data from an indexed PDF through hybrid retrieval,
GeoGPT, strict schema validation, and evidence citation checks.

`discover_taxa.py` scans indexed Chroma chunks with a local PBDB dictionary and
Latin-name rules, returning candidate taxa with chunk-level evidence.

`run_full_document_extraction.py` now builds a mention index and sentence-level
evidence units from the discovery report, creates a per-taxon evidence pack, and
validates citations against `unit_id`, `sentence_id`, and the source quote.

Sentence-level hybrid retrieval supplements mention-anchored evidence, while
sentences that cannot be attributed to the target taxon are routed to
`human_review_results` instead of being sent to the extraction prompt.

Evidence packs also expand mention sentences to the same paragraph and section
before applying entity-aware filtering.

Extraction prompts are grouped into `DIRECT_EVIDENCE`, `SECTION_CONTEXT`, and
`COMPARISON_EVIDENCE` with explicit target-taxon attribution rules.

Citations are validated against `unit_id`, `sentence_id`, and the source quote.
Validation failures and low-confidence comparison citations are routed to
`human_review_results`.

`run_full_document_extraction.py` also processes taxa concurrently, writes
atomically after each completed job, hashes prompts for response reuse, and can
resume a matching checkpoint with `--resume`.

`evaluate_extraction.py` audits citation validity, non-comparison cross-taxa
contamination, target-anchor evidence precision, and runtime. Supply a gold
annotation file to add field-level precision/recall and evidence recall.

The optional gold file uses this shape:

```json
{
  "taxa": [
    {
      "document_id": "document-id",
      "target_taxon": "Claraia aurita",
      "fields": {
        "record.scientific_name": "Claraia aurita"
      },
      "evidence_items": [
        {"field_path": "record.scientific_name", "unit_id": "unit-id"}
      ],
      "unit_labels": {"unit-id": "relevant"}
    }
  ]
}
```

`evidence_items.unit_id` may be replaced by `quote`. Without gold annotations,
field precision/recall and evidence recall remain null instead of being inferred
from success counts.
