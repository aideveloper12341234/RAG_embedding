"""Show the latest ingestion run and recorded alert attempts."""
import argparse
import os
from pathlib import Path

from dotenv import load_dotenv

from app.jobs.run_monitor import read_records


def main():
    load_dotenv(override=False)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-dir', default=os.getenv('CK27_RUN_DIR', '.state/runs'))
    args = parser.parse_args()
    directory = Path(args.run_dir)
    latest = max(read_records(directory), key=lambda run: run['started_at'], default=None)
    if latest:
        print(f"Latest run {latest['run_id']}: {latest['status']}")
        for label, key in (('Scheduled slot', 'slot'), ('Started', 'started_at'),
                           ('Finished', 'finished_at'), ('Processed documents', 'processed_documents'),
                           ('Skipped documents', 'skipped_documents'), ('Elapsed seconds', 'elapsed_seconds'),
                           ('Failure stage', 'failure_stage'), ('Error', 'error')):
            value = latest.get(key)
            print(f'{label}: {value if value is not None else "unavailable"}')
        for skip in latest.get('skips') or []:
            name = skip.get('name', skip['source_id'])
            print(f"Skipped {name} [{skip['source_id']}] ({skip['stage']}): {skip['reason']}")
    else:
        print('No ingestion runs recorded.')
    for alert in sorted(read_records(directory / 'alerts'), key=lambda item: item['slot']):
        result = 'sent' if alert['sent'] else f"send failed ({alert['error']})"
        print(f"Alert {alert['slot']} {alert['condition']} to {alert['recipient']}: {result}")


if __name__ == '__main__':
    main()
