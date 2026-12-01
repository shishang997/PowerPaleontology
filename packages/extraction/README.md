# extraction

Defines structured extraction targets for species-level palaeontological data.

Current scope:

- `TAXONOMIC_RANKS` contains the taxonomic rank field names.
- `DESCRIPTION_FIELDS` contains the descriptive section field names.
- Missing values are represented as `null`, never invented by the model.
- `ExtractionRequest` drives chunk-level evidence construction from explicit
  `ChunkScope` windows.
- `TaxonExtraction` validates the strict prompt response and its evidence citations.
- The strict prompt and parser connect chunk retrieval, model completion,
  and schema/evidence validation.
