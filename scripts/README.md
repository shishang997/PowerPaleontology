# scripts

`main.py` runs the refactored literature-extraction pipeline in fixed order:

```text
parse_document -> select_body_region -> build_chunks -> recognize_taxa ->
locate_mentions -> build_scopes -> retrieve_evidence -> extract_taxa ->
write_report
```

Run a dry run, which stops after evidence retrieval:

```powershell
python -m scripts.main --pdf data/1.pdf --dry-run
```

Run the full flow and write intermediate stage JSON:

```powershell
python -m scripts.main --pdf data/1.pdf --debug
```

With `--debug`, stage files are written under `data/output/debug/`. The full
flow writes its final report under `data/output/`.
