# Local daily ingestion and alerts

Run from the repository root with the project's Python environment.

```powershell
python test_ingestion_scheduler.py --time 02:00
python test_ingestion_scheduler.py --once
```

Use either command. The daily scheduler runs at the chosen local time while
the process is open. The one-time command runs the same job immediately.

Each run appends its status, duration, document counts, skip reasons, and any
error details to `.state/runs/ingestion.log.txt`. Failed runs include a local
alert in the same log. View the log with `python -m app.jobs.run_report`. Set `INGESTION_RUN_DIR`
in the process environment to change the storage location.

The chunker must return a failure exit code on errors and produce a fresh
`app/document_processing/output/chunks.json`. Include permitted exclusions
in the top-level `skipped_documents` array with a stable `source_id`, a
`reason`, and an optional `name`.

A closed scheduler cannot detect its own missed starts.
