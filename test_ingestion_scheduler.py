"""Schedule daily chunking and indexing, or run the same job once."""

import argparse
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from app.jobs.daily_index import ALERT_PERSON


ROOT = Path(__file__).resolve().parent


def run_job(scheduled=False):
    command = [sys.executable, '-m', 'app.jobs.daily_index', '--authoritative',
               '--extract', sys.executable, '-m', 'app.jobs.chunk_adapter', '{output}']
    if scheduled:
        command.insert(3, '--scheduled')
    result = subprocess.run(command, cwd=ROOT, check=False)
    return result.returncode


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--time', default='02:00', help='Daily local time in HH:MM format (default: 02:00)')
    parser.add_argument('--once', action='store_true', help='Run immediately once and exit')
    args = parser.parse_args(argv)
    try:
        scheduled = datetime.strptime(args.time, '%H:%M').time()
    except ValueError:
        parser.error('--time must be in HH:MM format')
    if args.once:
        return run_job()

    os.environ['INGESTION_DAILY_TIME'] = args.time
    directory = Path(os.getenv('INGESTION_RUN_DIR', os.getenv('CK27_RUN_DIR', '.state/runs')))
    directory.mkdir(parents=True, exist_ok=True)
    schedule_file = directory / 'next-scheduled-run.txt'
    now = datetime.now()
    if schedule_file.exists():
        next_run = datetime.fromisoformat(schedule_file.read_text(encoding='utf-8').strip())
        while next_run <= now:
            alert = f"{now:%Y-%m-%d %H:%M:%S} | ALERT for {ALERT_PERSON}: scheduled ingestion missed at {next_run:%Y-%m-%d %H:%M}"
            with (directory / 'ingestion.log.txt').open('a', encoding='utf-8') as log:
                log.write(alert + '\n\n\n\n')
            print(alert, flush=True)
            next_run += timedelta(days=1)
        next_run = datetime.combine(next_run.date(), scheduled)
        if next_run <= now:
            next_run += timedelta(days=1)
    else:
        next_run = datetime.combine(now.date(), scheduled)
        if next_run <= now:
            next_run += timedelta(days=1)
    schedule_file.write_text(next_run.isoformat(), encoding='utf-8')
    while True:
        print(f'Next run: {next_run.isoformat(sep=" ", timespec="minutes")} (local time)', flush=True)
        while datetime.now() < next_run:
            time.sleep(min(60, max(0, (next_run - datetime.now()).total_seconds())))
        next_run += timedelta(days=1)
        schedule_file.write_text(next_run.isoformat(), encoding='utf-8')
        run_job(scheduled=True)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print('\nScheduler stopped.', flush=True)
        sys.exit(0)
