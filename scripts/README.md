# PowerPaleontology Channels

Run the Gemini recognition channel first:

```powershell
python scripts/channel_01_gemini_recognition.py --json data/6.json --debug

The legacy PDF upload workflow remains available:

```powershell
python scripts/channel_01_gemini_recognition.py --pdf data/6.pdf --debug
```
```

Then run the GeoGPT rerank and field-fill channel:

```powershell
python scripts/channel_02_geogpt_rerank_fill.py --debug --top-k 5
```

Channel 1 writes stages 01–04. Channel 2 reads those files and writes
stages 05–09 plus the final report.
