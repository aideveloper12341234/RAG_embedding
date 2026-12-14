"""Run ingestion once and append a readable run log."""
import argparse
import json
import logging
import os
import subprocess
import uuid
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from time import monotonic

from app.document_processing.index_documents import IndexService

ALERT_PERSON = 'DeAngelo Smith'

def scheduled_slot(now):
    start_time = time.fromisoformat(os.getenv('INGESTION_DAILY_TIME', '02:00'))
    day = now.astimezone().date()
    slot = datetime.combine(day, start_time).astimezone(timezone.utc)
    if now < slot:
        slot = datetime.combine(day - timedelta(days=1), start_time).astimezone(timezone.utc)
    return slot


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--chunks', default=os.getenv('CK27_CHUNKS_PATH', 'app/document_processing/output/chunks.json'))
    parser.add_argument('--authoritative', action='store_true', help='Input contains the complete current corpus, not only changes')
    parser.add_argument('--run-dir', default=os.getenv('INGESTION_RUN_DIR', os.getenv('CK27_RUN_DIR', '.state/runs')))
    parser.add_argument('--scheduled', action='store_true')
    parser.add_argument('--extract', nargs=argparse.REMAINDER, help='Extractor command writing {output} in the run directory; must be last')
    args = parser.parse_args(argv)
    now = datetime.now(timezone.utc)
    started = monotonic()
    run_id = uuid.uuid4().hex
    directory = Path(args.run_dir)
    directory.mkdir(parents=True, exist_ok=True)
    record = {'run_id': run_id, 'started_at': now.isoformat(), 'status': 'running',
              'slot': scheduled_slot(now).isoformat() if args.scheduled else None}

    stage = 'extraction' if args.extract else 'validation'
    try:
        chunks = args.chunks
        if args.extract:
            output = directory.resolve() / f'{run_id}.chunks'
            subprocess.run([part.replace('{output}', str(output)) for part in args.extract], check=True)
            chunks = str(output)
        stage = 'validation'
        data = json.loads(Path(chunks).read_text(encoding='utf-8'))
        chunk_list = data if isinstance(data, list) else data.get('chunks')
        result = IndexService().index(chunks, authoritative=args.authoritative)
        record['processed_chunks'] = len(chunk_list) if isinstance(chunk_list, list) else None
        record['result'] = result
        record['processed_documents'] = result.get('processed_documents')
        if record['processed_documents'] is None and isinstance(chunk_list, list):
            sources = []
            for chunk in chunk_list:
                metadata = chunk.get('document_metadata', {}) if isinstance(chunk, dict) else {}
                source = (metadata.get('source_id') or metadata.get('source_uri') or metadata.get('document_name')) if isinstance(metadata, dict) else None
                if not isinstance(source, str) or not source.strip():
                    break
                sources.append(source)
            else:
                record['processed_documents'] = len(set(sources))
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
    finally:
        if args.extract:
            output.unlink(missing_ok=True)
    record['finished_at'] = datetime.now(timezone.utc).isoformat()
    record['elapsed_seconds'] = round(monotonic() - started, 3)
    record['skipped_documents'] = (len({entry['source_id'] for entry in record['skips']})
                                   if record['skips'] is not None else None)
    timestamp = now.astimezone().strftime('%Y-%m-%d %H:%M:%S %z')
    processed = record.get('processed_chunks')
    documents = record.get('processed_documents')
    skipped = record.get('skipped_documents')
    entry = (f"{timestamp} | {record['status'].upper()} | "
             f"Documents processed: {documents if documents is not None else 'unavailable'} | "
             f"Chunks processed: {processed if processed is not None else 'unavailable'} | "
             f"Skipped: {skipped if skipped is not None else 'unavailable'} | "
             f"Duration: {record['elapsed_seconds']}s")
    if code:
        entry += f"\nALERT for {ALERT_PERSON}: {record['failure_stage']} failed - {record['error']}"
    for skip in record.get('skips') or []:
        entry += f"\nSkipped {skip.get('name') or skip['source_id']} [{skip['source_id']}]: {skip['reason']}"
    with (directory / 'ingestion.log.txt').open('a', encoding='utf-8') as log:
        log.write(entry + '\n\n\n\n')
    print(entry, flush=True)
    return code


if __name__ == '__main__':
    raise SystemExit(main())
