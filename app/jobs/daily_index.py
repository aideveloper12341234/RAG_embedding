"""Run once, emit a durable JSON run record, and return a scheduler exit code."""
import argparse
import json
import logging
import os
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic

from dotenv import load_dotenv
from app.document_processing.index_documents import IndexService


def main(argv=None):
    load_dotenv(override=False)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--chunks', default=os.getenv('CK27_CHUNKS_PATH', 'app/document_processing/output/chunks.json'))
    parser.add_argument('--authoritative', action='store_true', help='Input contains the complete current corpus, not only changes')
    parser.add_argument('--run-dir', default=os.getenv('CK27_RUN_DIR', '.state/runs'))
    parser.add_argument('--scheduled', action='store_true')
    parser.add_argument('--extract', nargs='+', help='Extractor command writing {output} in the run directory')
    args = parser.parse_args(argv)
    from app.jobs.run_monitor import scheduled_slot
    now = datetime.now(timezone.utc)
    started = monotonic()
    run_id = uuid.uuid4().hex
    directory = Path(args.run_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f'{run_id}.json'
    record = {'run_id': run_id, 'started_at': now.isoformat(), 'status': 'running',
              'slot': scheduled_slot(now).isoformat() if args.scheduled else None}

    def save():
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(record, indent=2), encoding='utf-8')
        temporary.replace(path)

    save()
    stage = 'extraction' if args.extract else 'validation'
    try:
        chunks = args.chunks
        if args.extract:
            output = directory.resolve() / f'{run_id}.chunks'
            subprocess.run([part.replace('{output}', str(output)) for part in args.extract], check=True)
            chunks = str(output)
        stage = 'validation'
        result = IndexService().index(chunks, authoritative=args.authoritative)
        record['result'] = result
        record['processed_documents'] = result.get('processed_documents')
        record['skips'] = result.get('skips', [])
        record['status'] = 'succeeded'
        code = 0
    except Exception as exc:
        logging.exception('Index run %s failed', run_id)
        record.update(status='failed', error_type=type(exc).__name__, error=str(exc),
                      failure_stage=getattr(exc, 'stage', stage),
                      processed_documents=0 if hasattr(exc, 'skips') else None,
                      skips=getattr(exc, 'skips', None))
        code = 1
    record['finished_at'] = datetime.now(timezone.utc).isoformat()
    record['elapsed_seconds'] = round(monotonic() - started, 3)
    record['skipped_documents'] = (len({entry['source_id'] for entry in record['skips']})
                                   if record['skips'] is not None else None)
    save()
    print(json.dumps(record), flush=True)
    if code and not args.scheduled:
        alerts = directory / 'alerts'
        alerts.mkdir(parents=True, exist_ok=True)
        alert = {'slot': now.isoformat(), 'condition': 'failed', 'run_id': run_id,
                 'created_at': record['finished_at']}
        (alerts / f'manual-{run_id}.json').write_text(json.dumps(alert, indent=2), encoding='utf-8')
        print(f'ALERT: ingestion failed (run: {run_id})', flush=True)
    return code


if __name__ == '__main__':
    raise SystemExit(main())
