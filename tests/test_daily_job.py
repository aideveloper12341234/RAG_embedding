import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.jobs.daily_index import main


def test_fixture_run_records_document_counts_and_skip_reason(tmp_path, monkeypatch, capsys):
    from app.jobs.run_report import main as report
    import sys

    monkeypatch.setenv('LOCAL_SEARCH_DB', str(tmp_path / 'search.sqlite'))
    chunks = tmp_path / 'chunks.json'
    runs = tmp_path / 'runs'
    chunks.write_text(json.dumps({
        'chunks': [
            {'content': text, 'document_metadata': {'source_id': source, 'document_name': 'pressure.txt'}}
            for source, text in [('a', 'P-101 high discharge pressure'), ('a', 'Pressure procedure'),
                                 ('b', 'Second pressure procedure')]
        ],
        'skipped_documents': [{'source_id': 'c', 'name': 'empty.txt', 'reason': 'File is empty'}],
    }), encoding='utf-8')
    assert main(['--chunks', str(chunks), '--authoritative', '--run-dir', str(runs)]) == 0
    capsys.readouterr()
    monkeypatch.setattr(sys, 'argv', ['run_report', '--run-dir', str(runs)])
    report()
    output = capsys.readouterr().out
    assert 'Processed documents: 2' in output
    assert 'Skipped documents: 1' in output
    assert 'Elapsed seconds:' in output
    assert 'empty.txt [c] (extraction): File is empty' in output


def test_success_records_result_and_authoritative_flag():
    with TemporaryDirectory(dir=Path.cwd()) as directory:
        with patch('app.jobs.daily_index.IndexService') as service:
            service.return_value.index.return_value = {'records': 2}
            assert main(['--chunks', 'complete.json', '--authoritative', '--run-dir', directory]) == 0
            service.return_value.index.assert_called_once_with('complete.json', authoritative=True)
        record = json.loads(next(Path(directory).glob('*.json')).read_text())
        assert record['status'] == 'succeeded'
        assert record['result']['records'] == 2
        assert record['finished_at']


def test_failure_is_persisted_and_returns_nonzero():
    with TemporaryDirectory(dir=Path.cwd()) as directory:
        with patch('app.jobs.daily_index.IndexService') as service:
            service.return_value.index.side_effect = ValueError('incomplete corpus')
            assert main(['--run-dir', directory]) == 1
        record = json.loads(next(Path(directory).glob('*.json')).read_text())
        assert record['status'] == 'failed'
        assert record['error_type'] == 'ValueError'

