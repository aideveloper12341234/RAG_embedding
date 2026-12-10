"""Check scheduled ingestion independently and send alerts by SMTP."""
import argparse
import json
import os
import smtplib
import ssl
from datetime import date, datetime, time, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

from dotenv import load_dotenv


def slot_on(day):
    scheduled = time.fromisoformat(os.getenv('CK19_DAILY_TIME', '02:00'))
    return datetime.combine(day, scheduled).astimezone(timezone.utc)


def scheduled_slot(now):
    day = now.astimezone().date()
    slot = slot_on(day)
    return slot if now >= slot else slot_on(day - timedelta(days=1))


def read_records(directory):
    return [json.loads(path.read_text(encoding='utf-8')) for path in directory.glob('*.json')]


def send_email(alert):
    message = EmailMessage()
    message['From'] = os.environ['CK19_SMTP_FROM']
    message['To'] = alert['recipient']
    message['Subject'] = f"CK-19 ingestion {alert['condition']}"
    message.set_content(f"Scheduled slot: {alert['slot']}\nRun: {alert['run_id']}\n")
    with smtplib.SMTP(os.environ['CK19_SMTP_HOST'], int(os.getenv('CK19_SMTP_PORT', '587')), timeout=15) as smtp:
        smtp.starttls(context=ssl.create_default_context())
        if username := os.getenv('CK19_SMTP_USER'):
            smtp.login(username, os.environ['CK19_SMTP_PASSWORD'])
        smtp.send_message(message)


def check(directory, now, first_day, grace, timeout, recipient, send=send_email):
    runs = read_records(directory)
    alerts = directory / 'alerts'
    alerts.mkdir(parents=True, exist_ok=True)
    day = first_day
    failed_sends = False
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
            alert = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {
                'slot': key, 'condition': condition, 'recipient': recipient, 'run_id': run_id,
                'attempts': 0, 'sent': False,
            }
            if alert['sent']:
                continue
            alert['attempts'] += 1
            alert['attempted_at'] = now.isoformat()
            try:
                send(alert)
                alert.update(sent=True, error=None)
            except Exception as exc:
                alert['error'] = type(exc).__name__
                failed_sends = True
            temporary = path.with_suffix('.tmp')
            temporary.write_text(json.dumps(alert, indent=2), encoding='utf-8')
            temporary.replace(path)
            print(json.dumps(alert))
    return int(failed_sends)


def main():
    load_dotenv(override=False)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-dir', default=os.getenv('CK27_RUN_DIR', '.state/runs'))
    args = parser.parse_args()
    return check(Path(args.run_dir), datetime.now(timezone.utc),
                 date.fromisoformat(os.environ['CK19_FIRST_DAY']),
                 timedelta(minutes=int(os.getenv('CK19_START_GRACE_MINUTES', '10'))),
                 timedelta(minutes=int(os.getenv('CK19_RUNTIME_MINUTES', '60'))),
                 os.environ['CK19_ALERT_TO'])


if __name__ == '__main__':
    raise SystemExit(main())
