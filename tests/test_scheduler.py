import json
from datetime import date, timedelta

from app.jobs.run_monitor import check, slot_on


def test_on_time_failed_and_missed_slots(tmp_path, monkeypatch):
    monkeypatch.setenv('CK19_DAILY_TIME', '02:00')
    first = date(2026, 12, 1)
    second = first + timedelta(days=1)
    third = second + timedelta(days=1)
    for day, status in ((first, 'succeeded'), (second, 'failed')):
        slot = slot_on(day).isoformat()
        (tmp_path / f'{day}.json').write_text(json.dumps({
            'run_id': str(day), 'status': status, 'slot': slot, 'started_at': slot,
        }), encoding='utf-8')
    sent = []
    grace = timedelta(minutes=10)
    now = slot_on(third) + grace
    arguments = (tmp_path, now, first, grace, timedelta(hours=1), 'owner@example.test')
    assert check(*arguments, send=lambda alert: sent.append(alert.copy())) == 0
    assert [alert['condition'] for alert in sent] == ['failed', 'missed']
    assert all(alert['recipient'] == 'owner@example.test' for alert in sent)
    assert check(*arguments, send=lambda alert: sent.append(alert.copy())) == 0
    assert len(sent) == 2
