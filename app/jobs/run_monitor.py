"""Check scheduled ingestion independently and record local alerts."""
import argparse
import json
import os
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path



def slot_on(day):
    scheduled = time.fromisoformat(os.getenv('INGESTION_DAILY_TIME', os.getenv('CK19_DAILY_TIME', '02:00')))
    return datetime.combine(day, scheduled).astimezone(timezone.utc)


def scheduled_slot(now):
    day = now.astimezone().date()
    slot = slot_on(day)
    return slot if now >= slot else slot_on(day - timedelta(days=1))


def read_records(directory):
    return [json.loads(path.read_text(encoding='utf-8')) for path in directory.glob('*.json')]


def check(directory, now, first_day, grace, timeout):
    runs = read_records(directory)
    alerts = directory / 'alerts'
    alerts.mkdir(parents=True, exist_ok=True)
    day = first_day
    while day <= now.astimezone().date():
        slot = slot_on(day)
        day += timedelta(days=1)
        key = slot.isoformat()
        attempts = [run for run in runs if run.get('slot') == key]
        conditions = {}
        if now >= slot + grace and not any(
            datetime.fromisoformat(run['started_at']) <= slot + grace for run in attempts
        ):
            conditions['missed'] = None
        for run in sorted(attempts, key=lambda item: item['started_at']):
            if run['status'] == 'failed':
                conditions['failed'] = run['run_id']
            elif run['status'] == 'running' and now >= datetime.fromisoformat(run['started_at']) + timeout:
                conditions['timed out'] = run['run_id']
        for condition, run_id in conditions.items():
            path = alerts / f"{slot.strftime('%Y%m%dT%H%M%SZ')}-{condition}.json"
            if path.exists():
                continue
            alert = {'slot': key, 'condition': condition, 'run_id': run_id,
                     'created_at': now.isoformat()}
            temporary = path.with_suffix('.tmp')
            temporary.write_text(json.dumps(alert, indent=2), encoding='utf-8')
            temporary.replace(path)
            print(f"ALERT: ingestion {condition} for scheduled slot {key} (run: {run_id or 'none'})", flush=True)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-dir', default=os.getenv('INGESTION_RUN_DIR', os.getenv('CK27_RUN_DIR', '.state/runs')))
    args = parser.parse_args()
    directory = Path(args.run_dir)
    directory.mkdir(parents=True, exist_ok=True)
    start_file = directory / 'monitor-start-date.txt'
    configured = os.getenv('INGESTION_FIRST_DAY') or os.getenv('CK19_FIRST_DAY')
    if configured:
        first_day = date.fromisoformat(configured)
    else:
        if not start_file.exists():
            start_file.write_text(date.today().isoformat(), encoding='utf-8')
        first_day = date.fromisoformat(start_file.read_text(encoding='utf-8').strip())
    return check(directory, datetime.now(timezone.utc), first_day,
                 timedelta(minutes=int(os.getenv('INGESTION_START_GRACE_MINUTES', os.getenv('CK19_START_GRACE_MINUTES', '10')))),
                 timedelta(minutes=int(os.getenv('INGESTION_RUNTIME_MINUTES', os.getenv('CK19_RUNTIME_MINUTES', '60')))))


if __name__ == '__main__':
    raise SystemExit(main())
