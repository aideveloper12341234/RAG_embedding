# Local daily ingestion and alerts

Run from the `code` directory with the project's Python environment.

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

Set these in the task environment or a private `.env` file.

| Setting | Value |
|---|---|
| `CK27_RUN_DIR` | Shared run directory, default `.state/runs` |
| `CK19_FIRST_DAY` | First expected run date, YYYY-MM-DD in local time |
| `CK19_DAILY_TIME` | Daily local start time, default `02:00` |
| `CK19_START_GRACE_MINUTES` | Time before a missed-start alert, default 10 |
| `CK19_RUNTIME_MINUTES` | Time before a running job is flagged, default 60 |
| `CK19_ALERT_TO` | Named recipient's email address |
| `CK19_SMTP_HOST`, `CK19_SMTP_FROM` | SMTP relay and sender address |
| `CK19_SMTP_PORT` | STARTTLS port, default 587 |
| `CK19_SMTP_USER`, `CK19_SMTP_PASSWORD` | Credentials if the relay requires authentication |

Create two Windows Task Scheduler tasks using the full Python executable path
and the `code` directory as **Start in**. Set both tasks to run under an account
that can read the inputs and write to the run directory, even when logged out.
Select **Do not start a new instance** for both tasks.

1. At the configured daily time, run `-m app.jobs.daily_index --scheduled --authoritative --chunks <path>`.
   For live ingestion, substitute the extractor option described above.
2. At startup and periodically, run `-m app.jobs.run_monitor` under the same
   configuration. Run it every few minutes to detect failures and missed
   starts. Enable running the checker as soon as possible after a missed trigger.

Use `python -m app.jobs.run_report` to verify the latest run and see alert send
results. Give intended readers access to run the report or to a saved copy.
If the computer is off, the checker catches missed slots when it next runs.

Use a fixture and isolated run directory and index for the acceptance drill.
Let one scheduled run succeed and compare counts, duration, and reason details
with the fixture. At another scheduled time, use invalid input for a controlled
failure. Disable the ingestion task across a third slot while the checker
remains active. Restore the task afterward. Save the report and obtain the named
recipient's acknowledgement for both the failure and missed-start emails.

```powershell
python -m pytest -q tests/test_daily_job.py tests/test_scheduler.py
python test_query.py "P-101 high discharge pressure"
```
