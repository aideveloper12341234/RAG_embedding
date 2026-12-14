# Running and testing ingestion

Run ingestion once:

```powershell
python test_ingestion_scheduler.py --once
```

Or keep it running daily at 2:00 AM local time:

```powershell
python test_ingestion_scheduler.py --time 02:00
```

Check `.state/runs/ingestion.log.txt` for run results and local alerts.

To test a missed start, stop the scheduler, set the time in
`.state/runs/next-scheduled-run.txt` to a past time, then restart the scheduled
command. A missed-run alert should appear in the terminal and log.
