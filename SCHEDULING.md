# Local daily ingestion and alerts

Run from the `code` directory with the project's Python environment.

For the host chunker, `python test_ingestion_scheduler.py --once` runs
chunking and indexing as one recorded run. Use `--time 02:00` for a daily
schedule while the process is running. The independent monitor below must
still be scheduled, with `INGESTION_DAILY_TIME` matching the scheduler time.
The host chunker must produce a fresh `app/document_processing/output/chunks.json`,
return a failure exit code on errors, and include `skipped_documents` with
source IDs and reasons for excluded documents. Verify this on the host.

```powershell
python -m app.jobs.daily_index --chunks C:\path\to\chunks.json --authoritative
python -m app.jobs.run_report
```

Use a complete chunks file. For a live extractor, replace `--chunks ...` with
`--extract` followed by the extractor command and its arguments. Place the
extractor arguments last. Include `{output}` as the extractor's destination
path, which the job replaces with a unique file path. The extractor should
return nonzero if it cannot produce a complete input. Use stable
`document_metadata.source_id` values, especially for duplicate filenames.
Report permitted exclusions in the JSON's top-level `skipped_documents`
array. Each entry needs `source_id` and `reason`, with an optional `name`.
Provide demo chunks until the real host extractor is available.

Set these in the task environment if needed.

| Setting | Value |
|---|---|
| `INGESTION_RUN_DIR` | Shared run directory, default `.state/runs` |
| `INGESTION_FIRST_DAY` | Optional first expected run date, YYYY-MM-DD; defaults to the monitor's first day |
| `INGESTION_DAILY_TIME` | Daily local start time, default `02:00` |
| `INGESTION_START_GRACE_MINUTES` | Time before a missed-start alert, default 10 |
| `INGESTION_RUNTIME_MINUTES` | Time before a running job is flagged, default 60 |

Create two Windows Task Scheduler tasks using the full Python executable path
and the `code` directory as **Start in**. Set both tasks to run under an account
that can read the inputs and write to the run directory, even when logged out.
Select **Do not start a new instance** for both tasks.

1. At the configured daily time, run `-m app.jobs.daily_index --scheduled --authoritative --chunks <path>`.
   For live ingestion, substitute the extractor option described above.
2. At startup and periodically, run `-m app.jobs.run_monitor` under the same
   configuration. Run it every few minutes to detect failures and missed
   starts. Enable running the checker as soon as possible after a missed trigger.

Use `python -m app.jobs.run_report` to verify the latest run and see local alerts.
The monitor also prints new alerts and saves them in the run directory's `alerts`
folder. Give intended readers access to the report or a saved copy.
If the computer is off, the checker catches missed slots when it next runs.

Use a fixture and isolated run directory and index for the acceptance drill.
Let one scheduled run succeed and compare counts, duration, and reason details
with the fixture. At another scheduled time, use invalid input for a controlled
failure. Disable the ingestion task across a third slot while the checker
remains active. Restore the task afterward. Save the report and check the local
failure and missed-start alerts.

```powershell
python -m pytest -q tests/test_daily_job.py tests/test_scheduler.py
python test_query.py "P-101 high discharge pressure"
```
