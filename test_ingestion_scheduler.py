"""Schedule daily chunking and indexing, or run the same job once."""

import argparse
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path


ROOT = Path(__file__).resolve().parent


def run_job():
    command = [sys.executable, '-m', 'app.jobs.daily_index', '--authoritative',
               '--extract', sys.executable, '-m', 'app.jobs.chunk_adapter', '{output}']
    if os.environ.get('CK19_SCHEDULED_RUN') == '1':
        command.insert(3, '--scheduled')
    result = subprocess.run(command, cwd=ROOT, check=False)
    print('\nCK-19 run report:', flush=True)
    report = subprocess.run([sys.executable, '-m', 'app.jobs.run_report'], cwd=ROOT, check=False)
    return result.returncode or report.returncode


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

    os.environ['CK19_DAILY_TIME'] = args.time
    os.environ['CK19_SCHEDULED_RUN'] = '1'
    while True:
        now = datetime.now()
        next_run = datetime.combine(now.date(), scheduled)
        if next_run <= now:
            next_run += timedelta(days=1)
        print(f'Next run: {next_run.isoformat(sep=" ", timespec="minutes")} (local time)', flush=True)
        while datetime.now() < next_run:
            time.sleep(min(60, max(0, (next_run - datetime.now()).total_seconds())))
        run_job()


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print('\nScheduler stopped.', flush=True)
        sys.exit(0)
