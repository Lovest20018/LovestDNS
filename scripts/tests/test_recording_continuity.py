"""The isolated recorder check must keep evidence across failed samples."""
import json
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace

import pytest


@pytest.fixture
def monitor(monkeypatch):
    monkeypatch.setattr(sys, 'path', sys.path[:])
    check = runpy.run_path(str(Path(__file__).parents[1] / 'validate-query-recording.py'))['monitor_recording']
    clock = SimpleNamespace(now=0)
    clock.monotonic = lambda: clock.now
    clock.sleep = lambda seconds: setattr(clock, 'now', clock.now + seconds)
    monkeypatch.setitem(check.__globals__, 'time', clock)
    return check


def sample(n):
    return dict(enabled=True, active=True, session_id='first', sampled_at=n, source='linux_passive_entry_packets',
                counters=dict(stored_events=n, queries_observed=n))


def answer(ident):
    return {'rcode': 0, 'answers': 1}


def test_monitor_checks_last_probe_and_writes_deltas(monitor, tmp_path):
    output = tmp_path / 'samples.jsonl'
    samples = iter([sample(7), sample(8), sample(9)])
    result = monitor(2, lambda: next(samples), answer, output)
    rows = [json.loads(line) for line in output.read_text().splitlines()]
    assert result == {'queries': 2, 'elapsed_seconds': 2, 'samples': 3}
    assert rows[-1]['delta'] == {'stored_events': 1, 'queries_observed': 1}
    assert rows[-1]['sent'] == 2 and 'answer' not in rows[-1]


@pytest.mark.parametrize('change,reason', [
    ({'enabled': False}, 'inactive'), ({'active': False}, 'inactive'),
    ({'session_id': 'second'}, 'session changed'),
    ({'source': 'mosdns_entry_events'}, 'source changed'),
    ({'counters': {}}, 'counter reset'),
    ({'counters': dict(stored_events=8, queries_observed=8, queue_drops=1)}, 'capture loss'),
    ({'counters': dict(stored_events=7, queries_observed=8)}, 'probe count'),
])
def test_invalid_sample_fails_and_keeps_evidence(monitor, tmp_path, change, reason):
    output = tmp_path / 'samples.jsonl'
    samples = iter([sample(7), {**sample(8), **change}])
    with pytest.raises(ValueError, match=reason):
        monitor(1, lambda: next(samples), answer, output)
    rows = [json.loads(line) for line in output.read_text().splitlines()]
    assert len(rows) == 2 and reason in rows[-1]['error']


def test_probe_timeout_is_recorded(monitor, tmp_path):
    def timeout(ident):
        raise TimeoutError('DNS probe failed')

    output = tmp_path / 'samples.jsonl'
    with pytest.raises(TimeoutError):
        monitor(1, lambda: sample(0), timeout, output)
    row = json.loads(output.read_text())
    assert row['sent'] == 1 and 'DNS probe failed' in row['error']
