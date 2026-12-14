"""Show the latest ingestion run and recorded alerts."""
import argparse
import json
import os
from pathlib import Path


def read_records(directory):
    return [json.loads(path.read_text(encoding='utf-8')) for path in directory.glob('*.json')]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-dir', default=os.getenv('INGESTION_RUN_DIR', os.getenv('CK27_RUN_DIR', '.state/runs')))
    args = parser.parse_args()
    directory = Path(args.run_dir)
    log = directory / 'ingestion.log.txt'
    if log.exists():
        print(log.read_text(encoding='utf-8').rstrip())
        return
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
        print(f"Alert {alert['slot']}: {alert['condition']} (run: {alert.get('run_id') or 'none'})")


if __name__ == '__main__':
    main()
