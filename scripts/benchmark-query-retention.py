"""Offline 24-hour retention replay. Uses only synthetic addresses and queries."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'integrated'))
from runtime.query_store import DATABASE_BYTES, STORAGE_BYTES, Store


def replay(root, count, payload_size, db_limit=DATABASE_BYTES):
    end = int(time.time())
    start = end - 86400
    peak = 0
    # One 9600-event hour, with the remaining load spread over 23 hours.
    def event(i):
        offset = i * 3600 / 9600 if i < 9600 else 3600 + (i - 9600) * 82800 / (count - 9600)
        row = dict(id=str(i), observed_at=start + offset, domain=f'{i}.synthetic.cdn.example.test.',
                   qtype=28 if i % 2 else 1, source_ip=f'192.0.2.{i % 32 + 1}', outcome='response_observed',
                   rcode='NOERROR', elapsed_ms=13.2, timing_scope='mosdns_entry_processing', padding='')
        if i % 25:
            row['filter'] = {'action': 'pass'}
            row['resolution'] = {'route': 'custom_forward', 'trigger': 'auto_forward', 'upstream_ms': .6}
        else:
            row['filter'] = {'action': 'block'}
        row['padding'] = 'x' * (payload_size - len(json.dumps(row, separators=(',', ':'))))
        return row

    with closing(Store(root, max_bytes=db_limit)) as store:
        for i in range(0, count, 128):
            store.append([event(k) for k in range(i, min(i + 128, count))])
            peak = max(peak, sum(f.stat().st_size for f in root.glob('events.sqlite*')))
        store.prune(end)
        with closing(store.connect()) as db:
            kept, earliest, latest, size = db.execute(
                'SELECT count(*), min(observed), max(observed), avg(length(payload)) FROM events').fetchone()
            assert db.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
        assert peak <= STORAGE_BYTES and store.path.stat().st_size <= db_limit
        return dict(offered=count, kept=kept, hours=round((latest - earliest) / 3600, 3),
                    payload_bytes=size, database_bytes=store.path.stat().st_size, peak_bytes=peak)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--count', type=int, default=65000)
    parser.add_argument('--payload', type=int, default=800)
    options = parser.parse_args()
    if not 9600 < options.count <= 200000 or not 512 <= options.payload <= 4096:
        parser.error('Expected 9601–200000 events and 512–4096 payload bytes')
    with tempfile.TemporaryDirectory(prefix='query-retention-') as folder:
        for cap in (31 * 1024 * 1024, DATABASE_BYTES):
            print(json.dumps(replay(Path(folder) / str(cap), options.count, options.payload, cap)))
