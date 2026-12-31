from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import io
import ipaddress
import json
import os
from pathlib import Path
import queue
import socket
import socketserver
import sqlite3
import struct
import time
import threading
from types import SimpleNamespace

import pytest
from runtime.query_wire import Correlator, dns_message, name_at, MAX_PENDING, WAIT_SECONDS
from runtime.query_store import BLOCK_INDEX, STORAGE_BYTES, Store
from runtime.query_recorder import Recorder, validate_request
from runtime.query_capture import filter_program
from runtime import filter_events, query_recorder
from test_integrated_api import anonymous, client, AUTH
import server


def dns(reply=False, domain='example.test', qtype=1, ident=10, rcode=0):
    question = b''.join(bytes([len(p)]) + p.encode() for p in domain.split('.')) + b'\0' + struct.pack('!HH', qtype, 1)
    answer = b'\xc0\x0c' + struct.pack('!HHIH', 1, 1, 30, 4) + bytes([192, 0, 2, 8])
    return struct.pack('!6H', ident, 0x8180 | rcode if reply else 0x100, 1, int(reply and not rcode), 0, 0) + question + (answer if reply and not rcode else b'')


def packet(payload, reply=False, tcp=False, seq=1, flags=0x18, ipv6=False, port=15453):
    source, target = ('2001:db8::2', '2001:db8::1') if ipv6 else ('192.0.2.2', '192.0.2.1')
    sport, dport = 32123, port
    if reply:
        source, target, sport, dport = target, source, dport, sport
    if tcp:
        transport = struct.pack('!HHIIBBHHH', sport, dport, seq, 0, 0x50, flags, 4096, 0, 0) + payload
    else:
        transport = struct.pack('!HHHH', sport, dport, len(payload) + 8, 0) + payload
    src, dst = ipaddress.ip_address(source).packed, ipaddress.ip_address(target).packed
    if ipv6:
        return struct.pack('!IHBB', 6 << 28, len(transport), 6 if tcp else 17, 64) + src + dst + transport
    return struct.pack('!BBHHHBBH', 0x45, 0, 20 + len(transport), 1, 0, 64, 6 if tcp else 17, 0) + src + dst + transport


def correlator(transport='udp', **kwargs):
    events = []
    endpoints = [{'component': 'mosdns', 'address': '::', 'port': 15453, 'transport': transport}]
    return Correlator(endpoints, events.append, **kwargs), events


@pytest.mark.parametrize('ipv6', [False, True])
def test_real_wire_pair_has_client_transport_rcode_addresses_and_interval(ipv6):
    recorder, events = correlator()
    recorder.feed(packet(dns(), ipv6=ipv6), 100, 5)
    recorder.feed(packet(dns(True), True, ipv6=ipv6), 100.125, 5.125)
    assert len(events) == 1
    event = events[0]
    assert event['source_ip'] == ('2001:db8::2' if ipv6 else '192.0.2.2')
    assert event['elapsed_ms'] == 125 and event['rcode'] == 'NOERROR'
    assert event['addresses'] == ['192.0.2.8']
    assert event['cache_hit'] is None and event['branch'] is None
    assert event['timing_scope'] == 'passive_entry_packet_interval'


def test_negative_no_response_same_key_and_unmatched_are_distinct():
    recorder, events = correlator()
    recorder.feed(packet(dns()), 100, 5)
    recorder.feed(packet(dns()), 100.1, 5.1)
    recorder.feed(packet(dns(True, rcode=3), True), 100.2, 5.2)
    assert events[0]['rcode'] == 'NXDOMAIN' and events[0]['same_key_packets'] == 2
    recorder.feed(packet(dns(ident=20)), 101, 6)
    recorder.expire(6 + WAIT_SECONDS)
    assert events[1]['outcome'] == 'no_response_observed'
    assert events[1]['elapsed_ms'] is None and events[1]['rcode'] is None
    recorder.feed(packet(dns(True, ident=99), True), 102, 7)
    assert recorder.counters['unmatched_responses'] == 1


def test_tcp_requires_handshake_and_reassembles_split_length_prefix_and_payload():
    recorder, events = correlator('tcp')
    query, reply = dns(), dns(True)
    recorder.feed(packet(struct.pack('!H', len(query)) + query, tcp=True), 99, 1)
    assert recorder.counters['tcp_untracked_packets'] == 1
    recorder.feed(packet(b'', tcp=True, seq=100, flags=2), 100, 2)
    recorder.feed(packet(b'', True, True, seq=200, flags=0x12), 100, 2)
    frame = struct.pack('!H', len(query)) + query
    recorder.feed(packet(frame[:1], tcp=True, seq=101), 101, 3)
    recorder.feed(packet(frame[1:9], tcp=True, seq=102), 101.01, 3.01)
    recorder.feed(packet(frame[9:], tcp=True, seq=110), 101.02, 3.02)
    response = struct.pack('!H', len(reply)) + reply
    recorder.feed(packet(response, True, True, seq=201), 101.1, 3.1)
    assert len(events) == 1 and events[0]['elapsed_ms'] == 100
    assert events[0]['transport'] == 'tcp'


def test_tcp_gap_never_guesses_a_new_frame():
    recorder, events = correlator('tcp')
    recorder.feed(packet(b'', tcp=True, seq=100, flags=2), 100, 2)
    frame = struct.pack('!H', len(dns())) + dns()
    recorder.feed(packet(frame, tcp=True, seq=105), 101, 3)
    assert recorder.counters['tcp_gaps'] == 1 and not events and not recorder.pending


def test_tcp_activity_orders_stream_expiry_and_scans_are_throttled():
    recorder, _ = correlator('tcp')
    recorder.feed(packet(b'', tcp=True, seq=100, flags=2), 100, 1)
    recorder.feed(packet(b'', reply=True, tcp=True, seq=200, flags=0x12), 100.1, 1.1)
    recorder.feed(packet(b'', tcp=True, seq=101, flags=0x10), 109, 10)
    assert [key[2] for key in recorder.streams] == [15453, 32123]
    recorder.expire(11.05)
    recorder.expire(11.15)
    assert len(recorder.streams) == 2
    recorder.expire(11.26)
    assert [key[2] for key in recorder.streams] == [32123]
    assert recorder.counters['tcp_idle_expirations'] == 1


def test_saturated_recorder_replies_with_structured_retry():
    from runtime.ipc_server import BoundedThreadingMixIn

    class Server(BoundedThreadingMixIn, socketserver.TCPServer):
        pass

    def unexpectedly_admitted(*_):
        pytest.fail('The saturated request was admitted')

    accepted, peer = socket.socketpair()
    with accepted, peer, Server(('127.0.0.1', 0), unexpectedly_admitted,
                                max_workers=4, busy_response=query_recorder.IPC_BUSY_RESPONSE) as service:
        assert all(service.slots.acquire(blocking=False) for _ in range(4))
        service.process_request(accepted, None)
        peer.settimeout(1)
        with peer.makefile('rb') as stream:
            line = stream.readline()
            assert line.endswith(b'\n')
            assert json.loads(line) == {'ok': False, 'code': 'query_retry', 'error': '查询记录服务繁忙，请重试'}
            assert stream.read() == b''


def test_client_reads_retry_sent_before_it_could_send_request(monkeypatch):
    class RejectedSocket:
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def settimeout(self, _): pass
        def connect(self, _): pass
        def sendall(self, _): raise BrokenPipeError
        def makefile(self, _): return io.BytesIO(query_recorder.IPC_BUSY_RESPONSE)

    monkeypatch.setattr(socket, 'AF_UNIX', object(), raising=False)
    monkeypatch.setattr(socket, 'socket', lambda *_: RejectedSocket())
    with pytest.raises(query_recorder.QueryRetry, match='查询记录服务繁忙，请重试'):
        server.runtime_client.query_records_request({'operation': 'status'})


def test_only_confirmed_local_entry_is_correlated_and_pending_is_bounded():
    recorder, events = correlator(local_addresses={'192.0.2.99'})
    recorder.feed(packet(dns()), 100, 2)
    assert not recorder.pending
    recorder, events = correlator()
    recorder.feed(packet(dns(), port=53), 100, 2)
    assert not recorder.pending
    for ident in range(MAX_PENDING + 3):
        recorder.feed(packet(dns(ident=ident)), 100, 2)
    assert len(recorder.pending) == MAX_PENDING and recorder.counters['pending_evictions'] == 3
    recorder.reset()
    assert not recorder.pending and recorder.counters['discarded_pending'] == MAX_PENDING


def test_compression_loops_and_malformed_packets_are_bounded():
    with pytest.raises(ValueError):
        name_at(b'\xc0\x00', 0)
    recorder, events = correlator()
    recorder.feed(packet(b'invalid'), 100, 2)
    assert recorder.counters['unparsed_packets'] == 1 and not events
    wire = bytearray(dns(True)); wire[2] |= 2
    assert dns_message(wire)['addresses_complete'] is False


def test_classic_bpf_filter_accepts_only_supported_ip_protocol_and_ports():
    # Execute the tiny fixed cBPF subset against actual test packets. Kernel
    # acceptance and live capture are tested separately on isolated Linux.
    code = filter_program([15453])
    def accepted(data):
        pc, accumulator, x = 0, 0, 0
        while pc < len(code):
            op, jt, jf, value = code[pc]
            if op in (0x30, 0x28, 0x48):
                start, width = value + (x if op == 0x48 else 0), 1 if op == 0x30 else 2
                if start + width > len(data):
                    return False
                accumulator = int.from_bytes(data[start:start + width], 'big')
            elif op == 0x54: accumulator &= value
            elif op == 0xb1: x = (data[value] & 15) * 4
            elif op in (0x15, 0x45):
                yes = accumulator == value if op == 0x15 else bool(accumulator & value)
                pc += jt if yes else jf
            elif op == 0x06: return bool(value)
            else: raise AssertionError(op)
            pc += 1
        return False
    for ipv6 in (False, True):
        for tcp in (False, True):
            assert accepted(packet(dns(), tcp=tcp, ipv6=ipv6))
            assert accepted(packet(dns(True), True, tcp, ipv6=ipv6))
            assert not accepted(packet(dns(), tcp=tcp, ipv6=ipv6, port=53))
    wire = bytearray(packet(dns())); wire[6] |= 0x20
    assert not accepted(wire)


def event(ident=1):
    recorder, events = correlator()
    now = time.time()
    recorder.feed(packet(dns(ident=ident)), now, 1)
    recorder.feed(packet(dns(True, ident=ident), True), now + .001, 1.001)
    return events[0]


def create_legacy_events_table(db):
    db.execute('''CREATE TABLE events (seq INTEGER PRIMARY KEY AUTOINCREMENT, observed REAL NOT NULL,
                  source TEXT NOT NULL, domain TEXT NOT NULL, qtype INTEGER NOT NULL, payload TEXT NOT NULL)''')


def insert_legacy_event(db, value):
    db.execute('INSERT INTO events(observed,source,domain,qtype,payload) VALUES(?,?,?,?,?)',
               (value['observed_at'], value['source_ip'], value['domain'], value['qtype'], json.dumps(value)))


def test_store_retention_literal_filters_pagination_and_restart(tmp_path):
    store = Store(tmp_path, max_rows=3, max_age=20)
    events = [event(i) for i in range(5)]
    store.append(events)
    assert store.summary()['retained_rows'] == 3
    first = store.recent(limit=2)
    assert first['oldest_retained'] == min(item['observed_at'] for item in events[-3:])
    assert len(first['events']) == 2 and first['next_before']
    assert len(store.recent(before=first['next_before'])['events']) == 1
    assert not store.recent(domain='%')['events']
    assert len(store.recent(source='192.0.2.2', domain='EXAMPLE', qtype=1)['events']) == 3
    old = event(); old['observed_at'] -= 60
    store.append([old]); store.prune()
    assert store.summary()['retained_rows'] == 2
    assert len(Store(tmp_path, max_rows=3).recent()['events']) == 2
    store.clear()
    assert store.recent()['oldest_retained'] is None and store.recent()['history_trimmed']
    assert not store.recent()['events']


def test_overview_and_fixed_window_match_log_across_boundaries(tmp_path, monkeypatch):
    from runtime import query_store
    start = 1800000000
    end = start + 3600
    monkeypatch.setattr(query_store.time, 'time', lambda: end)
    db = Store(tmp_path)
    db.record_coverage(start, start + 600)
    db.record_coverage(start + 900, start + 1000)
    old = {'observed_at': start - 1, 'domain': 'example.test', 'source_ip': '192.0.2.1', 'qtype': 1}
    db.append([old, {**old, 'observed_at': start, 'outcome': 'response_observed', 'rcode': 'NOERROR', 'elapsed_ms': 1},
               {**old, 'observed_at': start, 'domain': 'long.example.test', 'outcome': 'response_observed', 'elapsed_ms': 2},
               {**old, 'observed_at': start + 300, 'source_ip': '192.0.2.2', 'outcome': 'no_response_observed', 'elapsed_ms': 500},
               {**old, 'observed_at': end}])
    result = db.analytics(1)
    assert result['total'] == 3 and result['source_count'] == 2
    assert result['p95_ms'] == 2 and result['latency_samples'] == 2
    assert [(b['count'], b['coverage']) for b in result['buckets'][:5]] == [
        (2, 'complete'), (1, 'complete'), (0, 'unknown'), (0, 'partial'), (0, 'unknown')]
    window = dict(start=start, end=start + 300, snapshot=result['snapshot'])
    db.append([{**old, 'observed_at': start}])
    matches = db.recent(**window, source='192.0.2.1', limit=1)
    assert len(matches['events']) == len(db.recent(**window, before=matches['next_before'])['events']) == 1
    assert len(db.recent(**window, exact='example.test')['events']) == 1
    assert len(db.recent(**window, response='NOERROR')['events']) == 1
    db.clear()
    assert db.recent(**window)['history_changed']
    assert db.analytics(1)['domains'] == []


@pytest.mark.parametrize('hours,width', [(1, 300), (24, 3600)])
def test_bucket_filter_counts_match_explicit_decisions_and_log(tmp_path, hours, width):
    store = Store(tmp_path)
    now = int(time.time())
    # Place the samples at a bucket boundary away from the retention cutoff.
    edge = now - width
    template = dict(event(), rcode='REFUSED')
    template.pop('filter', None)
    try:
        store.append([dict(template, observed_at=edge - 2),
                      dict(template, observed_at=edge - 1, filter={'action': 'allow'}),
                      dict(template, observed_at=edge, filter={'action': 'block'}),
                      dict(template, observed_at=edge + 1, filter={'action': 'pass'}),
                      dict(template, observed_at=now, filter={'action': 'block'})])
        summary = store.analytics(hours, now=now)
        assert (summary['total'], summary['evaluated'], summary['blocked']) == (4, 3, 1)
        assert [(b['count'], b['evaluated'], b['blocked']) for b in summary['buckets'][-3:]] == [
            (0, 0, 0), (2, 1, 0), (2, 2, 1)]
        for bucket in summary['buckets'][-2:]:
            page = store.recent(start=bucket['start'], end=bucket['end'],
                                snapshot=summary['snapshot'], decision='block')
            assert len(page['events']) == bucket['blocked']
    finally:
        store.close()


def test_old_query_database_preserves_events_but_coverage_is_unknown(tmp_path):
    import sqlite3
    timestamp = time.time() - 10
    with sqlite3.connect(tmp_path / 'events.sqlite') as db:
        db.execute('CREATE TABLE events (seq INTEGER PRIMARY KEY AUTOINCREMENT, observed REAL NOT NULL, source TEXT NOT NULL, domain TEXT NOT NULL, qtype INTEGER NOT NULL, payload TEXT NOT NULL)')
        db.execute('INSERT INTO events(observed,source,domain,qtype,payload) VALUES(?,?,?,?,?)',
                   (timestamp, '192.0.2.1', 'old.example.test', 1, '{}'))
    store = Store(tmp_path)
    result = store.analytics(1)
    assert result['total'] == 1 and result['latency_samples'] == 0
    assert all(bucket['coverage'] == 'unknown' for bucket in result['buckets'])


def test_store_physical_cap_applies_to_every_new_connection(tmp_path):
    with closing(Store(tmp_path, max_bytes=128 * 1024)) as store:
        with closing(store.connect()) as db:
            assert db.execute('PRAGMA max_page_count').fetchone()[0] == 32
            assert db.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'
        for batch in range(10):
            store.append([event(batch * 100 + i) for i in range(100)])
            assert sum(path.stat().st_size for path in tmp_path.glob('events.sqlite*')) <= STORAGE_BYTES
        assert store.path.stat().st_size <= 128 * 1024
        assert not (tmp_path / 'events.sqlite-journal').exists()


def test_wal_backpressure_bounds_disk_use_while_a_reader_pins_the_log(tmp_path):
    with closing(Store(tmp_path, max_bytes=128 * 1024)) as store:
        store.append([event()])
        with closing(store.connect()) as reader:
            reader.execute('BEGIN')
            assert reader.execute('SELECT count(*) FROM events').fetchone() == (1,)
            with pytest.raises(sqlite3.OperationalError, match='wal_budget'):
                for i in range(128):
                    store.append([event(i)])
            assert reader.execute('SELECT count(*) FROM events').fetchone() == (1,)
        assert sum(path.stat().st_size for path in tmp_path.glob('events.sqlite*')) <= STORAGE_BYTES
        count = store.row_count
        store.append([event(count + 1)])
        assert store.row_count == count + 1


def test_store_reuses_writer_and_reopens_after_errors_or_close(tmp_path, sqlite_trace):
    with closing(Store(tmp_path)) as store:
        writer = store._writer
        store.append([event()])
        store.record_coverage(10, 20)
        store.invalidate_coverage_after(15)
        store.prune()
        store.recent()
        store.analytics(1)
        store.clear()
        assert store._writer is writer
        assert sqlite_trace.count('PRAGMA journal_mode=WAL') == 1
        assert writer.execute('PRAGMA journal_mode').fetchone() == ('wal',)
        assert writer.execute('PRAGMA wal_autocheckpoint').fetchone() == (store.wal_autocheckpoint,)
        assert writer.execute('PRAGMA journal_size_limit').fetchone() == (store.wal_retain_bytes,)

        writer.close()
        store.append([event()])
        replacement = store._writer
        assert replacement is not writer
        with pytest.raises(sqlite3.IntegrityError):
            store.append([event(), dict(event(), source_ip=None)])
        assert store._writer is None and store.summary()['retained_rows'] == 1
        assert len(store.recent()['events']) == 1
        store.append([event()])
        assert store._writer is not replacement
        assert store.summary()['retained_rows'] == 2
        store.close()
        store.append([event()])
        assert store.summary()['retained_rows'] == 3
        assert sqlite_trace.count('PRAGMA journal_mode=WAL') == 4


def test_six_column_store_migrates_and_filters_mixed_event_versions(tmp_path, monkeypatch):
    now = int(time.time())
    template = dict(event(), observed_at=now - 10)
    values = [
        dict(template, elapsed_ms=3, filter={'action': 'block'}, rcode='REFUSED', timing_scope='mosdns_entry_processing'),
        dict(template, elapsed_ms=9, filter={'action': 'allow'}),
        dict(template, elapsed_ms=None, outcome='no_response_observed', rcode=None, filter={'action': 'pass'}),
    ]
    with closing(sqlite3.connect(tmp_path / 'events.sqlite')) as db, db:
        create_legacy_events_table(db)
        db.execute("""CREATE INDEX blocked_seq ON events(seq) WHERE json_extract(payload,'$.filter.action') = 'block'""")
        for value in values:
            insert_legacy_event(db, value)
    with closing(Store(tmp_path)) as store:
        store.append(values)
        with closing(store.connect()) as db:
            assert db.execute('SELECT schema_ver FROM events ORDER BY seq').fetchall() == [(0,)] * 3 + [(1,)] * 3
            assert db.execute("SELECT sql FROM sqlite_master WHERE name='blocked_seq'").fetchone() == (BLOCK_INDEX,)
            assert db.execute("SELECT seq FROM events WHERE filter_action='block' ORDER BY seq").fetchall() == [(1,), (4,)]
        overview = store.analytics(1, now=now)
        assert overview['total'] == overview['evaluated'] == 6
        assert overview['blocked'] == 2 and overview['p95_ms'] == 9 and overview['latency_samples'] == 4
        assert overview['latency_scopes'] == {'mosdns_entry_processing': 2, template['timing_scope']: 2}
        for i, criteria in enumerate(({'response': 'REFUSED', 'decision': 'block'},
                                      {'response': 'NOERROR', 'decision': 'allow'},
                                      {'response': 'no_response_observed', 'decision': 'pass'})):
            expected = [dict(values[i], sequence=i+4), dict(values[i], sequence=i+1)]
            assert store.recent(**criteria)['events'] == expected
            with monkeypatch.context() as patch:
                patch.setattr(store, 'has_typed_columns', False)
                assert store.recent(**criteria)['events'] == expected
                assert store.analytics(1, now=now) == overview


def test_typed_store_reads_without_evaluating_json_extract(tmp_path, monkeypatch):
    now = int(time.time())
    template = dict(event(), observed_at=now - 10)
    values = [dict(template, elapsed_ms=sample, timing_scope='mosdns_entry_processing' if sample <= 10 else 'passive_entry_packet_interval',
                   filter={'action': 'block' if sample <= 2 else 'allow'}) for sample in range(1, 21)]
    values += [dict(template, elapsed_ms=500, outcome='no_response_observed', rcode=None, filter={'action': 'pass'}),
               dict(template, elapsed_ms='999', filter=None), dict(template, elapsed_ms=True),
               dict(template, elapsed_ms=-1), dict(template, elapsed_ms=10 ** 400)]
    with closing(Store(tmp_path)) as store:
        store.append(values)
        with closing(store.connect()) as db:
            assert db.execute('SELECT elapsed_ms FROM events WHERE seq > 21 ORDER BY seq').fetchall() == [
                (None,), (None,), (-1.0,), (None,)]
            assert db.execute('SELECT DISTINCT schema_ver FROM events').fetchall() == [(1,)]
        connect = store.connect
        statements, json_calls = [], []

        def track_json(payload, path):
            json_calls.append(path)
            raise AssertionError('Unexpected JSON extraction for typed events')

        def traced_connection(**kwargs):
            db = connect(**kwargs)
            db.create_function('json_extract', 2, track_json, deterministic=True)
            db.set_trace_callback(statements.append)
            return db

        monkeypatch.setattr(store, 'connect', traced_connection)
        overview = store.analytics(1, now=now)
        assert overview['total'] == 25 and overview['latency_samples'] == 20 and overview['p95_ms'] == 19
        assert overview['p99_ms'] == 20 and overview['resolution_paths'] == []
        assert overview['blocked'] == 2 and overview['evaluated'] == 21
        assert overview['blocked_sources'] == [{'value': template['source_ip'], 'count': 2}]
        assert overview['latency_scopes'] == {'mosdns_entry_processing': 10, 'passive_entry_packet_interval': 10}
        assert len(store.recent(response='NOERROR', decision='allow')['events']) == 18
        blocked = [dict(values[1], sequence=2), dict(values[0], sequence=1)]
        assert store.recent(decision='block')['events'] == blocked
        assert any('INDEXED BY blocked_seq' in statement for statement in statements)
        monkeypatch.setattr(store, 'has_block_index', False)
        assert store.recent(decision='block')['events'] == blocked
        assert not json_calls


def test_forward_failure_snapshot_and_reasons(tmp_path):
    from runtime.filter_events import resolution
    now = int(time.time())
    old = {'route': 'forward_failed', 'upstream_ms': 2000}
    trace = resolution(dict(old, failure={'channel': 'dnscrypt', 'reason': 'timeout'}))
    row = dict(event(), observed_at=now - 1, rcode='NOERROR', answer_count=0)
    with closing(Store(tmp_path)) as store:
        store.append([dict(row, resolution=old, rcode='NXDOMAIN'), row, dict(row, resolution=trace)])
        stats = store.analytics(1, now=now)
        assert stats['forward_failures'] == [
            {'reason': 'timeout', 'final': 'empty', 'count': 1},
            {'reason': 'unknown', 'final': 'nxdomain', 'count': 1}]
        store.append([dict(row, resolution=trace)])
        args = dict(route='forward_failed', snapshot=stats['snapshot'], limit=1)
        first = store.recent(**args)
        assert first['events'][0]['resolution'] == trace
        store.has_typed_columns = False
        assert store.recent(before=first['next_before'], **args)['events'][0]['resolution'] == old
    with pytest.raises(ValueError):
        resolution(dict(old, failure={'channel': 'https://invalid', 'reason': 'timeout'}))
    with pytest.raises(ValueError):
        validate_request({'operation': 'recent', 'route': 'invalid'})


def test_selected_resolution_paths_group_only_observed_events(tmp_path):
    from runtime.filter_events import resolution
    now = int(time.time())
    template = dict(event(), observed_at=now - 1)
    rows = [dict(template, resolution=resolution({'route': 'unbound_forward', 'upstream_ms': ms}))
            for ms in (1.5, 2.5)]
    rows += [dict(template, resolution=resolution({'route': 'mosdns_cache'})), template,
             dict(template, outcome='no_response_observed', elapsed_ms=None,
                  resolution=resolution({'route': 'forward_failed', 'upstream_ms': 10}))]
    with closing(Store(tmp_path)) as store:
        store.append(rows)
        stats = store.analytics(1, now=now)
        assert stats['total'] == 5 and stats['resolution_paths'] == [
            {'route': 'unbound_forward', 'count': 2, 'mean_upstream_ms': 2, 'mean_elapsed_ms': 1, 'p95_elapsed_ms': 1},
            {'route': 'forward_failed', 'count': 1, 'mean_upstream_ms': 10, 'mean_elapsed_ms': None, 'p95_elapsed_ms': None},
            {'route': 'mosdns_cache', 'count': 1, 'mean_upstream_ms': None, 'mean_elapsed_ms': 1, 'p95_elapsed_ms': 1}]
        assert store.recent()['events'][0]['resolution'] == rows[-1]['resolution']
        store.has_typed_columns = False
        assert store.analytics(1, now=now) == stats
    for invalid in ({'route': 'mosdns_cache', 'upstream_ms': 1}, {'route': 'unbound_raw'},
                    {'route': 'dnscrypt', 'upstream_ms': -1}, {'route': 'dnscrypt', 'upstream_ms': True},
                    {'route': 'unknown', 'upstream_ms': 1}):
        with pytest.raises(ValueError):
            resolution(invalid)


def test_phase3_routes_triggers_groups_and_legacy_rows(tmp_path):
    from runtime.filter_events import resolution
    now = int(time.time())
    def row(route, trigger=None):
        trace = {'route': route} if route.startswith('mosdns_') else {'route': route, 'upstream_ms': 2}
        if trigger:
            trace['trigger'] = trigger
        return dict(event(), observed_at=now - 1, resolution=resolution(trace))

    rows = [row('unbound_raw', 'cn_local'), row('cn_fallback', 'cn_fallback'),
            row('custom_forward', 'auto_forward'), row('dnscrypt', 'force_dnscrypt_list'),
            row('mosdns_cache')]
    with closing(Store(tmp_path)) as store:
        store.append(rows)
        summary = store.analytics(1, now=now)
        assert {item['route'] for item in summary['resolution_paths']} == {
            'unbound_raw', 'cn_fallback', 'custom_forward', 'dnscrypt', 'mosdns_cache'}
        assert {'trigger': 'auto_forward', 'route': 'custom_forward', 'count': 1,
                'mean_upstream_ms': 2, 'mean_elapsed_ms': 1, 'p95_elapsed_ms': 1} in summary['resolution_triggers']
        assert summary['route_rankings']['cn']['domains'][0]['count'] == 2
        assert len(store.recent(route='cn')['events']) == 2
        assert len(store.recent(route='custom_forward', trigger='auto_forward')['events']) == 1

        window = {key: summary[key] for key in ('snapshot', 'start', 'end')}
        store.append([rows[2]])
        assert len(store.recent(**window, trigger='auto_forward')['events']) == 1
        first = store.recent(**window, route='cn', limit=1)
        store.has_typed_columns = False
        second = store.recent(**window, route='cn', before=first['next_before'])
        assert second['events'][0]['resolution']['route'] == 'unbound_raw'
        assert len(store.recent(**window, trigger='cn_local')['events']) == 1

    with pytest.raises(ValueError):
        resolution({'route': 'mosdns_cache', 'trigger': 'cn_local'})
    with pytest.raises(ValueError):
        resolution({'route': 'custom_forward', 'upstream_ms': 1, 'trigger': 'unsafe'})


@pytest.mark.parametrize('operation', ['clear', 'prune'])
def test_full_legacy_database_recovers_schema_after_space_is_freed(tmp_path, monkeypatch, operation):
    now = int(time.time())
    kept = dict(event(), observed_at=now - 10, rcode='REFUSED', filter={'action': 'block'}, padding='x' * 3000)
    with closing(sqlite3.connect(tmp_path / 'events.sqlite')) as db:
        db.execute('PRAGMA max_page_count=32')
        create_legacy_events_table(db)
        with pytest.raises(sqlite3.OperationalError) as error:
            for index in range(128):
                with db:
                    insert_legacy_event(db, kept if not index else dict(kept, observed_at=now - 100))
        assert (error.value.sqlite_errorcode == sqlite3.SQLITE_FULL
                if hasattr(sqlite3, 'SQLITE_FULL') else 'database or disk is full' in str(error.value).lower())
        assert db.execute('PRAGMA page_count').fetchone() == (32,)
        assert db.execute('PRAGMA freelist_count').fetchone() == (0,)

    def fail_second_alter():
        # Adding a nullable column can fit even in a dense SQLite file. Inject
        # FULL after the first ALTER to exercise rollback of a partial migration.
        error = sqlite3.OperationalError('database or disk is full')
        if hasattr(sqlite3, 'SQLITE_FULL'):
            error.sqlite_errorcode = sqlite3.SQLITE_FULL
        raise error

    class MigrationConnection(sqlite3.Connection):
        def execute(self, sql, *args):
            if sql.startswith('ALTER TABLE events ADD COLUMN outcome ') and fail_migration:
                fail_second_alter()
            return super().execute(sql, *args)

    fail_migration = True
    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, 'connect', lambda *args, **kwargs: connect(*args, factory=MigrationConnection, **kwargs))
    with closing(Store(tmp_path, max_bytes=128 * 1024, max_age=3600)) as store:
        assert not store.has_typed_columns and not store.has_block_index
        assert not store.has_coverage and not store.has_retention
        with closing(store.connect()) as db:
            assert len(db.execute('PRAGMA table_info(events)').fetchall()) == 6
        total = store.summary()['retained_rows']
        assert total > 1 and store.analytics(1, now=now)['blocked'] == total
        assert len(store.recent(response='REFUSED', decision='block')['events']) == total

        fail_migration = False
        if operation == 'clear':
            store.clear()
            expected = []
        else:
            store.prune(now=now + 3550)
            expected = [dict(kept, sequence=1)]
        assert store.has_typed_columns and store.has_block_index and store.has_coverage and store.has_retention
        assert store.recent(response='REFUSED', decision='block')['events'] == expected
        store.append([kept])
        assert store.recent(decision='block')['events'] == [dict(kept, sequence=total + 1), *expected]
        if operation == 'clear':
            assert store.path.stat().st_size < 128 * 1024
        else:
            assert store.path.stat().st_size == 128 * 1024
        assert sum(path.stat().st_size for path in tmp_path.glob('events.sqlite*')) <= STORAGE_BYTES


@pytest.mark.parametrize('operation', ['clear', 'prune'])
def test_reads_keep_schema_flags_from_before_snapshot(tmp_path, monkeypatch, operation):
    now = int(time.time())
    kept = dict(event(), observed_at=now - 10, rcode='REFUSED', filter={'action': 'block'})
    connect = sqlite3.connect
    with closing(connect(tmp_path / 'events.sqlite')) as db, db:
        create_legacy_events_table(db)
        insert_legacy_event(db, kept)
        insert_legacy_event(db, dict(kept, observed_at=now - 100))
    with monkeypatch.context() as patch:
        patch.setattr(Store, '_ensure_optional_schema', lambda *_: None)
        store = Store(tmp_path, max_age=3600)

    pinned = threading.Barrier(4, timeout=5)
    migrated = threading.Event()

    class PausedReadConnection(sqlite3.Connection):
        def execute(self, sql, *args):
            cursor = super().execute(sql, *args)
            if sql == "SELECT seq FROM sqlite_sequence WHERE name='events'":
                pinned.wait()
                assert migrated.wait(5)
            return cursor

    filters = {'response': 'REFUSED', 'decision': 'block'}
    def pending():
        return store.observed_sources(1, 25, 0, '', {}, end=now)

    with closing(store), ThreadPoolExecutor(max_workers=3) as readers:
        before_recent = store.recent(**filters)
        before_analytics = store.analytics(1, now=now)
        before_pending = pending()
        assert len(before_recent['events']) == before_analytics['blocked'] == 2
        assert before_pending['total'] == 1 and before_pending['items'][0]['count'] == 2
        with monkeypatch.context() as patch:
            patch.setattr(sqlite3, 'connect',
                          lambda *args, **kwargs: connect(*args, factory=PausedReadConnection, **kwargs))
            recent = readers.submit(store.recent, **filters)
            analytics = readers.submit(store.analytics, 1, now=now)
            sources = readers.submit(pending)
            try:
                pinned.wait()
                if operation == 'clear':
                    store.clear()
                else:
                    store.prune(now=now + 3550)
                assert store.has_typed_columns and store.has_block_index and store.has_coverage and store.has_retention
            finally:
                migrated.set()
            assert recent.result(timeout=5) == before_recent
            assert analytics.result(timeout=5) == before_analytics
            assert sources.result(timeout=5) == before_pending
        expected = [] if operation == 'clear' else [dict(kept, sequence=1)]
        assert store.recent(**filters)['events'] == expected
        assert store.analytics(1, now=now)['blocked'] == len(expected)
        assert sum(item['count'] for item in pending()['items']) == len(expected)


def test_settings_default_off_persist_and_clear_discards_old_generation(tmp_path):
    state, run = tmp_path / 'state', tmp_path / 'run'
    state.mkdir(); run.mkdir()
    recorder = Recorder(state, run)
    assert not recorder.status()['enabled']
    recorder.configure(True)
    assert Recorder(state, run).enabled
    previous = recorder.generation
    recorder.request({'operation': 'clear'})
    assert recorder.generation != previous
    for _ in range(600): recorder.emit(previous, event())
    assert recorder.events.qsize() == 512 and recorder.counters['queue_drops'] == 88
    recorder.configure(False)
    assert not Recorder(state, run).enabled


def test_recording_loss_baseline_follows_source_and_keeps_actual_history(tmp_path):
    recorder = Recorder(tmp_path, tmp_path)
    with closing(recorder.store):
        assert not recorder.status()['counters']
        recorder.configure(True)
        recorder.phase = 'recording'
        before = recorder.status()['counters']
        assert before['kernel_drops'] == before['queue_drops'] == 0
        assert 'core_event_drops' not in before
        recorder.count('kernel_drops', 7)
        recorder.core_active = True
        after = recorder.status()['counters']
        assert after['core_event_drops'] == 0 and after['kernel_drops'] == 7
        recorder.configure(False)
        assert recorder.status()['counters'] == {'kernel_drops': 7}


def test_recorder_counter_writers_share_the_snapshot_lock(tmp_path):
    recorder = Recorder(tmp_path, tmp_path)

    class LockedCounters(Counter):
        def __setitem__(self, key, value):
            assert recorder.lock._is_owned()
            super().__setitem__(key, value)

    recorder.counters = LockedCounters()
    recorder.events = queue.Queue(1)
    recorder.emit(0, event())
    capture, _ = correlator(counters=recorder.counters, counter_lock=recorder.lock)
    start = threading.Barrier(3)

    def count_packets():
        start.wait(timeout=2)
        for _ in range(200):
            capture.feed(packet(b'invalid'), 1, 1)

    def count_queue_drops():
        start.wait(timeout=2)
        for _ in range(200):
            recorder.emit(0, event())

    with closing(recorder.store), ThreadPoolExecutor(max_workers=2) as calls:
        capture_result = calls.submit(count_packets)
        emit_result = calls.submit(count_queue_drops)
        start.wait(timeout=2)
        for _ in range(100):
            counts = recorder.status()['counters']
            assert all(0 < value <= 200 for value in counts.values())
        capture_result.result(timeout=2)
        emit_result.result(timeout=2)
        assert recorder.status()['counters'] == {'unparsed_packets': 200, 'queue_drops': 200}


def test_filter_events_count_explicit_decisions_independently_of_rcode(tmp_path):
    now = int(time.time())
    raw = dict(epoch='a' * 32, client='192.0.2.1:54321', entry='192.0.2.2:53', transport='udp',
               name='ads.example.test.', qclass=1, started_us=(now - 1) * 10**6,
               finished_us=(now - 1) * 10**6, elapsed_ms=0, addresses_complete=True, truncated=False)
    rule = dict(revision='b' * 64, id='c' * 24, source='local', rule='ads.example.test')
    rows = []
    for code, kind, addresses in [(0, 1, ['0.0.0.0']), (0, 28, ['::']), (0, 65, []), (3, 1, []), (5, 1, [])]:
        for action in ('block', 'allow', 'pass', None):
            event_data = dict(raw, sequence=len(rows) + 1, rcode=code, qtype=kind,
                              answer_count=len(addresses), addresses=addresses)
            if action:
                event_data['filter'] = dict(rule, action=action)
            if action != 'block':
                event_data['resolution'] = dict(route='other_upstream', upstream_ms=1)
            rows.append(filter_events.decode(event_data))
    with closing(Store(tmp_path)) as store:
        store.append(rows)
        overview = store.analytics(1, now=now)
        assert (overview['total'], overview['evaluated'], overview['blocked']) == (20, 15, 5)
        assert sum(bucket['blocked'] for bucket in overview['buckets']) == 5
        hits = store.recent(decision='block')['events']
        assert Counter(row['rcode'] for row in hits) == {'NOERROR': 3, 'NXDOMAIN': 1, 'REFUSED': 1}
        assert all('resolution' not in row for row in hits)
    event_data['filter'] = dict(rule, action='block')
    with pytest.raises(ValueError, match='inconsistent_resolution'):
        filter_events.decode(event_data)
    with pytest.raises(ValueError, match='filter_response_mismatch'):
        filter_events.decode(dict(event_data, rcode=2))


def test_core_events_times_out_partial_frame_and_closes_listener(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(filter_events, 'READ_TIMEOUT', .15)
    recorder = Recorder(tmp_path, Path('.'))
    events = queue.Queue()
    monkeypatch.setattr(recorder.core_events, 'ingest', events.put_nowait)

    has_unix = hasattr(socket, 'AF_UNIX')
    if not has_unix:
        # Exercise real stream reads and shutdown on Windows Python too.
        class LoopbackListener(socket.socket):
            def bind(self, name):
                Path(name).touch()
                super().bind(('127.0.0.1', 0))

        monkeypatch.setattr(filter_events, 'socket', SimpleNamespace(
            AF_UNIX=socket.AF_INET, SOCK_STREAM=socket.SOCK_STREAM, socket=LoopbackListener))

    def connect():
        connection = socket.socket(listener.family, socket.SOCK_STREAM)
        connection.settimeout(2)
        try:
            connection.connect(address)
        except OSError:
            connection.close()
            raise
        return connection

    try:
        recorder.core_events.start()
        listener = recorder.core_events.listener
        assert listener is not None
        address = str(recorder.core_events.socket) if has_unix else listener.getsockname()
        with connect() as stalled:
            stalled.sendall(b'{')
            assert stalled.recv(1) == b''

        with connect() as idle:
            idle.sendall(b'{"sequence":1}\n')
            assert events.get(timeout=2) == {'sequence': 1}
            time.sleep(.2)
            idle.sendall(b'invalid\n{"sequence":2}\n')
            assert events.get(timeout=2) == {'sequence': 2}
            with connect() as replacement:
                replacement.sendall(b'{"sequence":3}\n')
                assert events.get(timeout=2) == {'sequence': 3}
                assert recorder.status()['counters']['core_event_drops'] == 2
                recorder.stop()
                assert replacement.recv(1) == b''

        assert listener.fileno() == -1 and not recorder.core_events.worker.is_alive()
        assert not recorder.core_events.socket.exists()
    finally:
        recorder.stop()
        recorder.store.close()


def test_slow_write_keeps_status_and_emit_responsive_and_clear_fences_old_events(tmp_path, monkeypatch):
    recorder = Recorder(tmp_path, tmp_path)
    recorder.configure(True)
    previous = recorder.generation
    old, fresh = event(1), dict(event(2), domain='after-clear.example.')
    append_entered, release_append, fresh_written = threading.Event(), threading.Event(), threading.Event()
    clear_entered, release_clear = threading.Event(), threading.Event()
    append, clear = recorder.store.append, recorder.store.clear

    def slow_append(events):
        with recorder.store.lock:
            append_entered.set()
            assert release_append.wait(5)
            append(events)
            if fresh in events:
                fresh_written.set()

    def slow_clear():
        clear_entered.set()
        assert release_clear.wait(5)
        clear()

    monkeypatch.setattr(recorder.store, 'append', slow_append)
    monkeypatch.setattr(recorder.store, 'clear', slow_clear)
    recorder.emit(previous, old)
    writer = threading.Thread(target=recorder.write_loop, daemon=True)
    writer.start()
    try:
        with ThreadPoolExecutor(max_workers=2) as calls:
            try:
                assert append_entered.wait(2)
                clearing = calls.submit(recorder.request, {'operation': 'clear'})
                status = calls.submit(recorder.status).result(timeout=1)
                assert status['enabled'] and status['retained_rows'] == 0
                calls.submit(recorder.emit, previous, old).result(timeout=1)
                assert not clear_entered.is_set() and recorder.generation == previous

                release_append.set()
                assert clear_entered.wait(2)
                with pytest.raises(RuntimeError, match='采集状态已改变'):
                    recorder.analytics(1)
                recorder.emit(previous, old)
                recorder.emit(recorder.generation, fresh)
                release_clear.set()
                clearing.result(timeout=2)
                assert fresh_written.wait(2)
                assert [value['domain'] for value in recorder.store.recent()['events']] == [fresh['domain']]
                assert recorder.counters['discarded_events'] >= 1
            finally:
                release_append.set()
                release_clear.set()
    finally:
        recorder.stop()
        writer.join(timeout=2)
        recorder.store.close()
    assert not writer.is_alive()


def test_disabling_recording_waits_for_in_flight_write(tmp_path, monkeypatch):
    recorder = Recorder(tmp_path, tmp_path)
    recorder.configure(True)
    append_entered, release_append, disable_started = (threading.Event() for _ in range(3))
    append = recorder.store.append

    def slow_append(events):
        append_entered.set()
        assert release_append.wait(5)
        append(events)

    def disable():
        disable_started.set()
        return recorder.request({'operation': 'configure', 'enabled': False})

    monkeypatch.setattr(recorder.store, 'append', slow_append)
    recorder.emit(recorder.generation, event())
    writer = threading.Thread(target=recorder.write_loop, daemon=True)
    writer.start()
    try:
        with ThreadPoolExecutor(max_workers=2) as calls:
            try:
                assert append_entered.wait(2)
                disabling = calls.submit(disable)
                assert disable_started.wait(2)
                from concurrent.futures import TimeoutError as FutureTimeoutError
                with pytest.raises((TimeoutError, FutureTimeoutError)):
                    disabling.result(timeout=.2)
                status = calls.submit(recorder.status).result(timeout=1)
                assert status['enabled'] and status['retained_rows'] == 0
                release_append.set()
                status = disabling.result(timeout=2)
                assert not status['enabled'] and status['retained_rows'] == 1
            finally:
                release_append.set()
    finally:
        recorder.stop()
        writer.join(timeout=2)
        recorder.store.close()
    assert not writer.is_alive()


@pytest.mark.parametrize('scenario', ['shared', 'error', 'clear'])
def test_recorder_analytics_singleflight_for_the_same_generation_and_hours(tmp_path, monkeypatch, scenario):
    recorder = Recorder(tmp_path, tmp_path)
    recorder.store.append([dict(event(), observed_at=time.time() - 10)])
    analytics = recorder.store.analytics
    started, release, following = threading.Event(), threading.Event(), threading.Event()
    requests = []

    def slow_analytics(hours):
        requests.append(hours)
        started.set()
        assert release.wait(5)
        if scenario == 'error':
            raise sqlite3.OperationalError('injected analytics failure')
        return analytics(hours)

    def request():
        return recorder.request({'operation': 'analytics', 'hours': 1})

    monkeypatch.setattr(recorder.store, 'analytics', slow_analytics)
    with closing(recorder.store), ThreadPoolExecutor(max_workers=2) as clients:
        leader = clients.submit(request)
        try:
            assert started.wait(2)
            flight = recorder.summary_flights[(recorder.generation, 1)]
            wait = flight.done.wait

            def track_wait(timeout):
                assert timeout == 1.5
                following.set()
                return wait(timeout)

            monkeypatch.setattr(flight.done, 'wait', track_wait)
            follower = clients.submit(request)
            assert following.wait(1)
            with pytest.raises(RuntimeError, match='正在计算解析概览'):
                recorder.analytics(24)
            if scenario == 'clear':
                recorder.request({'operation': 'clear'})
        finally:
            release.set()

        if scenario == 'shared':
            first, second = leader.result(timeout=2), follower.result(timeout=2)
            assert first == second == request()
            assert first['total'] == first['status']['retained_rows'] == 1
        else:
            error, match = ((sqlite3.OperationalError, 'injected analytics failure') if scenario == 'error'
                            else (RuntimeError, '采集状态已改变'))
            for client in (leader, follower):
                with pytest.raises(error, match=match):
                    client.result(timeout=2)
            assert not recorder.summary_cache
        assert requests == [1] and not recorder.summary_flights
        monkeypatch.setattr(recorder.store, 'analytics', analytics)
        assert request()['total'] == (0 if scenario == 'clear' else 1)


@pytest.mark.parametrize('value', [{'operation': 'configure', 'enabled': 1}, {'operation': 'recent', 'limit': 101},
    {'operation': 'recent', 'before': True}, {'operation': 'recent', 'source': 'host.example'},
    {'operation': 'recent', 'filename': '/tmp/arbitrary'}, {'operation': 'shell'}, {'operation': 'recent', 'domain': 'a' * 254}])
def test_recording_protocol_rejects_unbounded_or_arbitrary_requests(value):
    with pytest.raises((ValueError, TypeError)): validate_request(value)


def test_sensitive_query_routes_are_admin_only_validate_and_use_shared_envelope(client, monkeypatch):
    api = client[0]
    calls = []
    def records(payload):
        calls.append(validate_request(payload))
        return {'enabled': False}
    monkeypatch.setattr(server.runtime_client, 'query_records_request', records)
    for path, method in [('/query-recording', 'get'), ('/query-recording', 'put'), ('/query-records', 'get'), ('/query-records', 'delete')]:
        assert getattr(server.app.test_client(), method)('/api/v1' + path).status_code == 401
    assert api.put('/api/v1/query-recording', headers=AUTH, json={'enabled': True}).get_json()['data']['enabled'] is False
    assert calls[-1] == {'operation': 'configure', 'enabled': True}
    assert api.put('/api/v1/query-recording', headers=AUTH, json={'enabled': 'yes'}).status_code == 400
    assert api.get('/api/v1/query-records?limit=101', headers=AUTH).status_code == 400
    assert api.get('/api/v1/query-records?limit=1&limit=2', headers=AUTH).status_code == 400
    response = api.get('/api/v1/query-records?source=192.0.2.2&qtype=28', headers=AUTH)
    assert response.status_code == 200 and response.headers['Cache-Control'] == 'no-store'
    assert calls[-1]['qtype'] == 28
    for value in ('-1', '1.5', '30001', '', '1&min_elapsed_ms=1'):
        assert api.get('/api/v1/query-records?min_elapsed_ms=' + value, headers=AUTH).status_code == 400
    for ms in (0, 1000, 30000):
        assert api.get(f'/api/v1/query-records?min_elapsed_ms={ms}&route=local_hosts', headers=AUTH).status_code == 200
        assert calls[-1]['min_elapsed_ms'] == ms
    path = '/api/v1/query-records?route=custom_forward&trigger=auto_forward&snapshot=42'
    assert api.get(path, headers=AUTH).status_code == 200
    assert calls[-1] == dict(operation='recent', route='custom_forward', trigger='auto_forward', snapshot=42)
    assert api.get('/api/v1/query-records?trigger=', headers=AUTH).status_code == 400
    for suffix in ('&trigger=custom_mod', '&route=cache', 'x'):
        assert api.get(path + suffix, headers=AUTH).status_code == 400
    monkeypatch.setattr(server.runtime_client, 'query_records_request', lambda _: (_ for _ in ()).throw(RuntimeError('unavailable')))
    assert api.get('/api/v1/query-recording', headers=AUTH).get_json()['error']['code'] == 'UNAVAILABLE'


def test_browser_recording_writes_require_csrf(client, monkeypatch):
    from test_browser_auth import provision
    api, _, state = client
    csrf = provision(client)
    calls = []
    monkeypatch.setattr(server.runtime_client, 'query_records_request', lambda body: calls.append(body) or {'enabled': False})
    assert api.get('/api/v1/query-recording').status_code == 200
    for method, route in [('put', '/query-recording'), ('delete', '/query-records')]:
        assert getattr(api, method)('/api/v1' + route, json={'enabled': False}).status_code == 403
        assert getattr(api, method)('/api/v1' + route, json={'enabled': False}, headers={'X-CSRF-Token': csrf}).status_code == 200
    assert calls[-1]['operation'] == 'clear'


def test_stale_capture_status_never_claims_active(tmp_path):
    recorder = Recorder(tmp_path, tmp_path)
    recorder.configure(True)
    recorder.phase = 'recording'
    recorder.updated_at = time.time() - 6
    value = recorder.status()
    assert value['phase'] == 'unavailable' and not value['active'] and value['reason'] == 'recorder_stale'


def test_source_devices_are_normalized_persistent_and_instance_scoped(client, monkeypatch, tmp_path):
    from test_browser_auth import provision

    api, _, state = client
    path = '/api/v1/source-devices'
    body = {'ip': '2001:0DB8:0000::8', 'name': '  客厅电视  '}
    assert server.app.test_client().get(path).status_code == 401
    csrf = {'X-CSRF-Token': provision(client)}
    assert api.put(path, json=body).status_code == 403
    saved = api.put(path, json=body, headers=csrf).get_json()['data']
    assert saved['devices'] == {'2001:db8::8': '客厅电视'}
    second = api.put(path, json={'ip': '192.0.2.8', 'name': '客厅电视'}, headers=csrf).get_json()['data']
    assert second['devices'] == {'2001:db8::8': '客厅电视', '192.0.2.8': '客厅电视'}
    assert second['instance_id'] == saved['instance_id']

    for bad in ({**body, 'ip': 'fe80::1%eth0'}, {**body, 'ip': 'host.test'},
                {**body, 'name': '中' * 65}, {**body, 'name': '客厅\n电视'}):
        assert api.put(path, json=bad, headers=csrf).status_code == 400
    from test_integrated_api import sign_in
    with server.app.test_client() as reopened:
        sign_in(reopened, state)
        assert reopened.get(path, headers=AUTH).get_json()['data'] == second
        other_state = tmp_path / 'isolated-devices'
        monkeypatch.setattr(server, 'STATE_DIR', other_state)
        sign_in(reopened, other_state)
        isolated = reopened.get(path, headers=AUTH).get_json()['data']
        assert isolated['devices'] == {} and isolated['instance_id'] != saved['instance_id']
        monkeypatch.setattr(server, 'STATE_DIR', state)
        assert reopened.get(path, headers=AUTH).get_json()['data'] == second
    assert api.put(path, json={**body, 'name': '改名'}, headers=csrf).get_json()['data']['devices']['2001:db8::8'] == '改名'
    assert api.put(path, json={**body, 'name': ''}, headers=csrf).get_json()['data']['devices'] == {'192.0.2.8': '客厅电视'}


def test_source_devices_database_initializes_once_per_inode(client, sqlite_trace):
    api, _, state = client
    route = '/api/v1/source-devices'
    assert api.put(route, headers=AUTH, json={'ip': '192.0.2.3', 'name': 'test device'}).status_code == 200
    path = state / 'source-devices.sqlite'
    if os.name == 'posix':
        assert path.stat().st_mode & 0o777 == 0o600
    sqlite_trace.clear()
    assert api.get(route, headers=AUTH).get_json()['data']['devices'] == {'192.0.2.3': 'test device'}
    assert any(sql == 'SELECT ip, name FROM devices' for sql in sqlite_trace)
    assert all(sql.startswith('SELECT ') for sql in sqlite_trace)

    replacement = state / 'replacement.sqlite'
    replacement.touch()
    replacement.replace(path)
    assert api.get(route, headers=AUTH).get_json()['data']['devices'] == {}


def test_source_devices_schema_survives_first_operation_rollback(client, monkeypatch, sqlite_schema_transaction):
    api, _, state = client
    route = '/api/v1/source-devices'
    body = {'ip': '192.0.2.3', 'name': 'test device'}

    def fail_response(_):
        raise RuntimeError('injected device response failure')

    with sqlite_schema_transaction(state / 'source-devices.sqlite'), monkeypatch.context() as patch:
        patch.setattr(server, 'jsonify', fail_response)
        assert api.put(route, headers=AUTH, json=body).status_code == 500

    assert api.get(route, headers=AUTH).get_json()['data']['devices'] == {}
    saved = api.put(route, headers=AUTH, json=body).get_json()['data']
    assert saved['devices'] == {body['ip']: body['name']}


def test_source_devices_database_rejects_symlink_after_initialization(client, file_symlink):
    api, _, state = client
    route = '/api/v1/source-devices'
    body = {'ip': '192.0.2.3', 'name': 'test device'}
    assert api.put(route, headers=AUTH, json=body).status_code == 200
    path = state / 'source-devices.sqlite'
    target = state / 'other.sqlite'
    path.rename(target)
    file_symlink(path, target)
    assert api.get(route, headers=AUTH).status_code == 500
    assert api.put(route, headers=AUTH, json={**body, 'name': 'changed'}).status_code == 500
    with sqlite3.connect(target) as db:
        assert db.execute('SELECT name FROM devices').fetchone() == ('test device',)


def test_live_records_can_keep_snapshot_without_a_fixed_time_window(tmp_path):
    store = Store(tmp_path)
    store.append([event(1), event(2), event(3)])
    first = store.recent(limit=2)
    assert [item['sequence'] for item in first['events']] == [3, 2]
    store.append([event(4)])
    request = validate_request({'operation': 'recent', 'snapshot': first['snapshot'], 'limit': 2})
    request.pop('operation')
    assert store.recent(**request) == first
    assert [item['sequence'] for item in store.recent(**request, before=first['next_before'])['events']] == [1]
    assert store.recent(limit=1)['events'][0]['sequence'] == 4


@pytest.mark.parametrize('ipv6', [False, True])
@pytest.mark.parametrize('wall_step', [0, .2, -.2])
def test_slow_entry_check_keeps_pending_query_but_real_clock_step_resets(tmp_path, monkeypatch, ipv6, wall_step):
    # Exercise the actual capture loop and wire correlator without real sockets.
    # A query stays pending while the next entry check takes 150 ms instead of
    # 10 ms. Both clocks advance together unless an actual wall step is given.
    clock = SimpleNamespace(mono=0.0, step=0.0, checks=0, receives=0)
    recorder = Recorder(tmp_path, tmp_path)
    recorder.configure(True)
    events, captures = [], []

    def endpoints(_):
        index = clock.checks
        clock.checks += 1
        clock.mono += (.01, .15, .01)[index]
        if index == 1:
            clock.step += wall_step
        return [{'component': 'mosdns', 'address': '::', 'port': 15453, 'transport': 'udp'}]

    wall = lambda: 1000 + clock.mono + clock.step

    class Capture:
        closed = False

        def __init__(self, _):
            captures.append(self)

        def drops(self):
            return 0

        def receive(self):
            clock.receives += 1
            clock.mono += 1
            if clock.receives == 3:
                recorder.stop()
                return None
            reply = clock.receives == 2
            return packet(dns(reply), reply=reply, ipv6=ipv6), wall()

        def close(self):
            self.closed = True

    monkeypatch.setattr(query_recorder, 'time', SimpleNamespace(time=wall, monotonic=lambda: clock.mono))
    monkeypatch.setattr(query_recorder, 'entry_endpoints', endpoints)
    monkeypatch.setattr(query_recorder, 'local_addresses', lambda: {'192.0.2.1', '2001:db8::1'})
    monkeypatch.setattr(query_recorder, 'PacketSocket', Capture)
    monkeypatch.setattr(recorder.core_events, 'renew', lambda *_: None)
    monkeypatch.setattr(recorder, 'emit', lambda generation, value: events.append(value))
    with closing(recorder.store):
        recorder.capture_loop()
    assert len(captures) == 1 and captures[0].closed
    assert recorder.counters['clock_resets'] == int(bool(wall_step))
    assert recorder.counters['discarded_pending'] == int(bool(wall_step))
    if wall_step:
        assert not events and recorder.counters['unmatched_responses'] == 1
    else:
        assert len(events) == 1 and events[0]['outcome'] == 'response_observed'
        assert events[0]['rcode'] == 'NOERROR' and events[0]['elapsed_ms'] == pytest.approx(1150)


def test_routing_schema_upgrade_and_device_ranks(tmp_path):
    now = int(time.time())
    old = dict(event(), observed_at=now - 5, resolution={'route': 'other_upstream', 'upstream_ms': 2})
    with closing(Store(tmp_path)) as store:
        store.append([old])
    with closing(sqlite3.connect(store.path)) as db:
        db.execute('ALTER TABLE events DROP COLUMN resolution_trigger')
    device = dict(device_id='a' * 32, name='test', addresses=['192.0.2.1', '192.0.2.2'], binding_revision='b' * 64)
    with closing(Store(tmp_path)) as store:
        assert store.recent()['events'] == [dict(old, sequence=1)]
        assert store.analytics(1, now=now, devices=[device])['route_rankings']['custom_forward'] == {
            'domains': [], 'sources': [], 'device_sources': []}
        rows = [dict(old, source_ip=ip, resolution=dict(route='custom_forward', upstream_ms=1, trigger=basis))
                for ip, basis in zip(device['addresses'], ('auto_forward', 'force_forward_list'))]
        store.append([*rows, dict(event(), observed_at=now - 1, filter={'action': 'block'}),
                      dict(event(), observed_at=now - 1)])
        summary = store.analytics(1, now=now, devices=[device])
        assert summary['route_rankings']['custom_forward']['device_sources'][0]['count'] == 2
        assert sum(item['count'] for item in summary['resolution_paths']) == 3
        assert summary['total'] == 5 and summary['blocked'] == 1
        assert len(store.recent(route='unknown')['events']) == 1
        assert len(store.recent(route='direct')['events']) + len(store.recent(route='overseas')['events']) == 4
        assert store.recent(route='custom_forward', trigger='force_forward_list')['events'][0]['source_ip'] == '192.0.2.2'

def test_slow_path_snapshot_and_legacy_latency(tmp_path):
    now = int(time.time())
    base = dict(event(), observed_at=now - 5)
    trace = dict(route="unbound_raw", trigger="cn_local", upstream_ms=1)
    rows = [dict(base, resolution=trace, elapsed_ms=i * 100) for i in range(1, 21)]
    rows += [dict(base, elapsed_ms=999), dict(base, elapsed_ms=1000),
             dict(base, filter={"action": "block"}, elapsed_ms=1),
             dict(base, resolution={"route": "forward_failed", "upstream_ms": 2},
                  elapsed_ms=None, outcome="no_response_observed")]
    for route in ("local_hosts", "local_policy"):
        rows.append(dict(base, resolution=filter_events.resolution({"route": route})))
        with pytest.raises(ValueError):
            filter_events.resolution({"route": route, "upstream_ms": 2})
    with closing(Store(tmp_path)) as store:
        store.append(rows)
        result = store.analytics(1, now)
        assert result["slow_threshold_ms"] == 1000
        assert result["slow_count"] == result["buckets"][-1]["slow"] == 12
        assert result["buckets"][-1]["failed"] == 1
        assert len(store.recent(route='attention')['events']) == 3
        assert result["unknown_path"] == dict(count=2, mean_elapsed_ms=999.5, p95_elapsed_ms=1000)
        for key in ("resolution_paths", "resolution_triggers"):
            assert result[key][0]["p95_elapsed_ms"] == 1900
            assert result[key][0]["mean_elapsed_ms"] == 1050
        window = {key: result[key] for key in ("snapshot", "start", "end")}
        first = store.recent(**window, min_elapsed_ms=1000, limit=2)
        store.has_typed_columns = False
        assert store.analytics(1, now) == result
        store.append([dict(base, elapsed_ms=1500)])
        assert len(store.recent(**window, min_elapsed_ms=1000)["events"]) == 12
        assert len(store.recent(**window, min_elapsed_ms=1000, before=first["next_before"])["events"]) == 10
        assert len(store.recent(**window, min_elapsed_ms=0)["events"]) == len(rows) - 1

def test_summary_checks_optional_timing_contract(client, monkeypatch, tmp_path):
    with closing(Store(tmp_path / 'recordings')) as store:
        stats = store.analytics(1)
    path = '/api/v1/query-records/summary'
    api = client[0]
    monkeypatch.setattr(server.runtime_client, 'query_records_request', lambda _: stats)
    assert api.get(path, headers=AUTH).get_json()['data']['slow_count'] == 0
    for patch in ({'slow_threshold_ms': 999}, {'slow_count': True}, {'unknown_path': {}},
                  {'resolution_triggers': [{'p95_elapsed_ms': '2'}]},
                  {'buckets': [{'count': 1, 'slow': 0, 'failed': 2}]}):
        monkeypatch.setattr(server.runtime_client, 'query_records_request', lambda _: {**stats, **patch})
        assert api.get(path, headers=AUTH).status_code == 503


def test_phase_evidence_is_bounded_and_optional():
    base = dict(route='custom_forward', upstream_ms=2, trigger='auto_forward')
    for row in [base, dict(base, auto_check_ms=302, prefer_ipv4_ms=310, check_timeout=True, check_result='timeout', response_origin='upstream'),
                dict(route='cn_fallback', upstream_ms=14, trigger='cn_fallback', response_origin='upstream', cn_negative_votes=2, raw_wait_ms=12.5),
                dict(route='forward_failed', upstream_ms=2000, trigger='cn_fallback', response_origin='failure_synthesized',
                     failure={'reason': 'timeout', 'channel': 'multiple'}),
                dict(route='local_policy', prefer_ipv4_ms=12, response_origin='policy', cn_aaaa_shadow='hit')]:
        assert filter_events.resolution(row) == row
    for extra in [dict(check_timeout=True), dict(auto_check_ms=True), dict(prefer_ipv4_ms=-1),
                  dict(auto_check_ms=30001), dict(auto_check_ms=300, check_timeout=1),
                  dict(check_result='private'), dict(auto_check_ms=10, check_result='bogus'),
                  dict(response_origin='unknown'), dict(response_origin='cache'), dict(response_origin='failure_synthesized'),
                  dict(cn_negative_votes=0), dict(cn_negative_votes=17),
                  dict(cn_negative_votes=True), dict(raw_wait_ms=-1), dict(cn_aaaa_shadow='maybe')]:
        with pytest.raises(ValueError):
            filter_events.resolution(dict(base, **extra))
    for bad in [
        dict(route='mosdns_cache', response_origin='failure_synthesized'),
        dict(route='mosdns_cache', response_origin='upstream'),
        dict(route='local_policy', response_origin='upstream'),
        dict(route='local_policy', raw_wait_ms=1.0),
        dict(route='mosdns_cache', cn_negative_votes=2),
        dict(route='dnscrypt', upstream_ms=10, cn_negative_votes=2),
        dict(route='dnscrypt', upstream_ms=10, raw_wait_ms=5.0),
        dict(route='forward_failed', upstream_ms=10, response_origin='policy'),
    ]:
        with pytest.raises(ValueError):
            filter_events.resolution(bad)


def test_query_store_capacity_tiers_scale_storage_budget(tmp_path):
    from runtime.query_store import CAPACITY_TIERS, capacity_limits
    assert capacity_limits({}) == CAPACITY_TIERS['standard']
    assert capacity_limits({'QUERY_RECORD_CAPACITY': 'unknown'}) == CAPACITY_TIERS['standard']
    large = capacity_limits({'QUERY_RECORD_CAPACITY': 'large'})
    assert large == (200000, 48 * 3600, 192 * 1024 * 1024, 400 * 1024 * 1024)
    with closing(Store(tmp_path / 'large', *large)) as store:
        limits = store.summary()['limits']
        assert limits['rows'] == 200000 and limits['retention_seconds'] == 48 * 3600
        assert limits['database_bytes'] == 192 * 1024 * 1024 and limits['storage_bytes'] == 400 * 1024 * 1024
    # Enlarging max_bytes without enlarging storage_bytes must still be rejected.
    with pytest.raises(ValueError, match='query_database_exceeds_limit'):
        Store(tmp_path / 'bad', max_bytes=192 * 1024 * 1024)
    # Filling beyond a smaller limit blocks downgrade until clear() compacts the file.
    shrink_dir = tmp_path / 'shrink'
    with closing(Store(shrink_dir, max_rows=2000, max_age=3600, max_bytes=256 * 1024, storage_bytes=1024 * 1024)) as store:
        now = time.time()
        batch = [dict(id=f'e:{i}', observed_at=now + i * 1e-4, response_at=now + i * 1e-4,
                      source_ip='192.0.2.1', source_port=50000 + i % 1000, entry_address='192.0.2.2', entry_port=53,
                      component='mosdns', transport='udp', domain=f'd{i:04d}.example.test.', qtype=1, qclass=1,
                      record_type='A', same_key_packets=1, outcome='response_observed', rcode='NOERROR',
                      rcode_value=0, answer_count=1, addresses=['192.0.2.9'], addresses_complete=True,
                      truncated=False, elapsed_ms=1.0, branch=None, cache_hit=None,
                      timing_scope='mosdns_entry_processing') for i in range(400)]
        for offset in range(0, len(batch), 100):
            store.append(batch[offset:offset + 100])
        with store._write_connection() as db:
            db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        assert store.path.stat().st_size > 128 * 1024
    with pytest.raises(ValueError, match='query_database_exceeds_limit'):
        Store(shrink_dir, max_rows=2000, max_age=3600, max_bytes=128 * 1024, storage_bytes=1024 * 1024)
    with closing(Store(shrink_dir, max_rows=2000, max_age=3600, max_bytes=256 * 1024, storage_bytes=1024 * 1024)) as store:
        store.clear()
        assert store.path.stat().st_size < 128 * 1024
    with closing(Store(shrink_dir, max_rows=2000, max_age=3600, max_bytes=128 * 1024, storage_bytes=1024 * 1024)) as shrunk:
        assert shrunk.recent()['events'] == []


def test_query_store_clear_reports_vacuum_and_checkpoint_busy_failures(tmp_path, monkeypatch):
    from runtime import query_store
    from runtime.query_recorder import QueryRetry, Recorder
    from runtime.query_store import CompactionError

    # 1) Simulated VACUUM failure must raise CompactionError (never silently pass).
    fail_mode = {'vacuum': True, 'busy': False}
    real_connect = sqlite3.connect

    class FaultyConnection(sqlite3.Connection):
        def execute(self, sql, *args):
            if sql == 'VACUUM' and fail_mode['vacuum']:
                raise sqlite3.OperationalError('disk full during vacuum')
            if sql == 'PRAGMA wal_checkpoint(TRUNCATE)' and fail_mode['busy']:
                return super().execute('SELECT 1, 0, 0')
            return super().execute(sql, *args)

    monkeypatch.setattr(sqlite3, 'connect', lambda *a, **kw: real_connect(*a, factory=FaultyConnection, **kw))
    d1 = tmp_path / 'rec1'
    d1.mkdir()
    recorder = Recorder(d1, d1)
    try:
        with pytest.raises(CompactionError, match='query_database_compact_failed'):
            recorder.store.clear()
        with pytest.raises(QueryRetry, match='物理收缩未完成'):
            recorder.request({'operation': 'clear'})
        # 2) Busy WAL checkpoint on a small DB reports compacted=False; on an oversized DB
        #    (> standard limit) it raises CompactionError -> QueryRetry.
        fail_mode['vacuum'] = False
        fail_mode['busy'] = True
        assert recorder.store.clear() == {'compacted': False, 'compact_reason': 'busy'}
        status_busy = recorder.request({'operation': 'clear'})
        assert status_busy['compacted'] is False and status_busy['compact_reason'] == 'busy'
        monkeypatch.setattr(query_store, 'DATABASE_BYTES', 4096)
        with pytest.raises(CompactionError, match='query_database_compact_busy'):
            recorder.store.clear()
        with pytest.raises(QueryRetry, match='物理收缩未完成'):
            recorder.request({'operation': 'clear'})
        # 3) Clearing succeeds cleanly and reports compacted=True once transient busy/failure clears.
        fail_mode['busy'] = False
        status = recorder.request({'operation': 'clear'})
        assert status['retained_rows'] == 0 and status['compacted'] is True and status['compact_reason'] is None
    finally:
        recorder.store.close()
