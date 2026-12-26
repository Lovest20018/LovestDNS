"""Measure raw and device queries while a disposable, full database accepts writes."""
import argparse
from collections import defaultdict
from contextlib import closing
import json
from pathlib import Path
import statistics
import sqlite3
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'integrated'))

from runtime.query_recorder import Recorder
from runtime.source_devices import DATABASE, migrate, read_catalog


def mixed_fields(index):
    """Every ten events include two blocks, six other decisions and two unknowns."""
    case = index % 10
    if case >= 8:
        return {}
    if case < 2:
        return {'filter': {'action': 'block'}, 'rcode': 'REFUSED', 'addresses': [],
                'timing_scope': 'mosdns_entry_processing'}
    route = ('mosdns_cache', 'mosdns_stale', 'unbound_raw', 'unbound_forward', 'dnscrypt', 'forward_failed')[case - 2]
    result = {'filter': {'action': 'allow' if case == 2 else 'pass'},
              'timing_scope': 'mosdns_entry_processing', 'resolution': {'route': route}}
    if case >= 4:
        result['resolution']['upstream_ms'] = .5
    if case in (6, 7):
        result.update(rcode='REFUSED' if case == 6 else 'SERVFAIL', addresses=[])
    return result


def measure(root, *, mixed=False):
    recorder = Recorder(root, root)
    end = int(time.time()) - 1
    addresses = [f'198.18.{index // 256}.{index % 256}' if index % 2 == 0 else f'2001:db8::{index:x}'
                 for index in range(10_240)]
    quiet_id = 'f' * 32
    quiet_ip = '2001:db8:ffff::1'
    with closing(sqlite3.connect(root / DATABASE)) as db, db:
        migrate(db)
        for index in range(256):
            device_id = f'{index:032x}'
            db.execute('INSERT INTO device_groups VALUES (?,?,NULL)', (device_id, f'Synthetic device {index}'))
            db.executemany('INSERT INTO device_addresses VALUES (?,?)',
                           [(address, device_id) for address in addresses[2 * index:2 * index + 2]])
        db.execute('INSERT INTO device_groups VALUES (?, ?, NULL)', (quiet_id, 'No queries'))
        db.execute('INSERT INTO device_addresses VALUES (?, ?)', (quiet_ip, quiet_id))
    device = next(item for item in read_catalog(root) if item['device_id'] == '0' * 32)
    event = {'domain': 'capacity.example.test.', 'elapsed_ms': .7, 'qtype': 1, 'source_ip': '192.0.2.20',
             'outcome': 'response_observed', 'rcode': 'NOERROR', 'addresses': ['192.0.2.1'],
             'timing_scope': 'passive_entry_packet_interval', 'context': 'fixture padding ' * 5}
    for start in range(0, 104_000, 128):
        recorder.store.append([{**event, 'id': str(start + row),
                                'observed_at': end - 86399 + 86399 * (start + row) / 104064,
                                'domain': f'{row}.capacity.example.test.',
                                'source_ip': addresses[(start + row) % len(addresses)],
                                **(mixed_fields(start + row) if mixed else
                                   {'filter': {'action': 'block' if (start + row) % 3 == 0 else 'pass'}})}
                               for row in range(128)])

    recorder.configure(True)
    writer = threading.Thread(target=recorder.write_loop)
    finished = threading.Event()
    sidecars = [recorder.store.path.with_name('events.sqlite-' + suffix) for suffix in ('wal', 'shm', 'journal')]
    peak_pending = 0
    offered = 0
    peak_disk = recorder.store.path.stat().st_size

    def produce():
        nonlocal peak_pending, peak_disk, offered
        while not finished.is_set():
            now = time.time()
            for i in range(16):
                recorder.emit(recorder.generation, {**event, 'observed_at': now, 'id': f'{now}:{i}',
                                                    **(mixed_fields(offered) if mixed else {})})
                offered += 1
            peak_pending = max(peak_pending, recorder.events.qsize())
            journal_bytes = 0
            for path in sidecars:
                try:
                    journal_bytes += path.stat().st_size
                except FileNotFoundError:
                    pass
            peak_disk = max(peak_disk, recorder.store.path.stat().st_size + journal_bytes)
            finished.wait(.04)

    producer = threading.Thread(target=produce)
    writer.start()
    load_start = time.monotonic()
    producer.start()
    samples = defaultdict(list)
    windows = {}

    def timed(key, request):
        started = time.perf_counter()
        result = recorder.request(request)
        samples[key].append(round((time.perf_counter() - started) * 1000, 2))
        return result

    try:
        for trial in range(4):
            for hours in (1, 24):
                # Compare fresh scans both ways around, while the writer runs.
                for group in (('raw', 'devices') if trial % 2 == 0 else ('devices', 'raw')):
                    with recorder.lock:
                        recorder.summary_cache.clear()
                    request = {'operation': 'analytics', 'hours': hours}
                    if group == 'devices':
                        request['group'] = 'devices'
                    result = timed(f'{hours}h_{group}', request)
                    assert result['total'] == sum(row['count'] for row in result['buckets'])
                    if mixed:
                        for key in ('evaluated', 'blocked'):
                            assert result[key] == sum(row[key] for row in result['buckets'])
                        assert 0 < result['blocked'] < result['evaluated'] < result['total']
                        assert sum(row['count'] for row in result['resolution_paths']) == result['evaluated'] - result['blocked']
                    windows[hours] = result['total']
                page = timed(f'{hours}h_pending', {'operation': 'observed_sources', 'hours': hours})
                timed(f'{hours}h_device_page', {'operation': 'recent', 'limit': 50, 'decision': 'block',
                      'start': page['start'], 'end': page['end'], 'snapshot': page['snapshot'],
                      'device_id': device['device_id'], 'device_revision': device['binding_revision']})
                if hours == 24:
                    window = {key: page[key] for key in ('start', 'end', 'snapshot')}
                    for key, filters in (('24h_source_no_match', {'source': quiet_ip}),
                                         ('24h_device_no_match', {'device_id': quiet_id})):
                        assert timed(key, {'operation': 'recent', **window, **filters})['events'] == []
    finally:
        finished.set()
        producer.join()
        with recorder.lock:
            load_end = time.monotonic()
            stored_during_load = recorder.counters['stored_events']
        load_seconds = load_end - load_start
        deadline = time.monotonic() + 5
        while not recorder.events.empty() and time.monotonic() < deadline:
            time.sleep(.025)
        recorder.stop()
        writer.join()
        drain_seconds = time.monotonic() - load_end
        recorder.store.close()
    state = recorder.store.summary()
    return {'samples_ms': samples, 'median_ms': {key: statistics.median(values) for key, values in samples.items()},
            'max_ms': {key: max(values) for key, values in samples.items()}, 'window_totals': windows,
            'fixture_addresses': len(addresses), 'workload': 'mixed' if mixed else 'original',
            'offered': offered, 'load_seconds': round(load_seconds, 3),
            'stored_during_load': stored_during_load, 'drain_seconds': round(drain_seconds, 3),
            'stored_per_second': round(stored_during_load / load_seconds, 2),
            'rows': state['retained_rows'], 'database_bytes': state['database_bytes'], 'peak_storage_bytes': peak_disk,
            'peak_pending': peak_pending, 'pending_after_drain': recorder.events.qsize(), 'counters': dict(recorder.counters)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mixed', action='store_true', help='Include cache, upstream, failed and undecided events')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='lovestdns-query-analytics-') as temp:
        print(json.dumps(measure(Path(temp), mixed=args.mixed), sort_keys=True))
