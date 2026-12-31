"""Exercise the real MosDNS entry with only loopback DNS and private runtime state."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import platform
import socket
import socketserver
import statistics
import struct
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrated'))

from runtime.dns_filter import FilterManager, core_call
from runtime.filter_rules import parse
from runtime.query_recorder import Recorder
from runtime.query_wire import dns_message

FILTERS = '\n'.join((
    'exact.example.test', '||ads.example.test^', '@@||ok.ads.example.test^',
    '0.0.0.0 hosts.example.test', ':: ipv6hosts.example.test',
    '*-ad.sm.cn*', '*-ad.video.yximgs.com*', '*-ad.wtzw.com*', '*-be-pack-sign.pglstatp-toutiao.com*',
    '@@||ok-ad.sm.cn^',
))

FRAGMENT_CASES = {
    'cdn-ad.sm.cn': True, 'cdn-ad.sm.cn.extra.test': True, 'cdn-ad.sm.cnx': True,
    'cdn-ad.video.yximgs.com': True, 'cdn-ad.wtzw.com': True, 'cdn-be-pack-sign.pglstatp-toutiao.com': True,
    'ad.sm.cn': False, 'cdn-adxsm.cn': False, 'cdn-ad.wtz.com': False, 'ok-ad.sm.cn': False,
}


def wait(predicate, timeout=5):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        try:
            value = predicate()
        except OSError:
            value = None
        if value:
            return value
        time.sleep(.025)
    raise AssertionError('condition not reached')


def request(name, qtype=1, ident=451):
    question = b''.join(bytes([len(label)]) + label.encode('ascii') for label in name.split('.'))
    return struct.pack('!6H', ident, 256, 1, 0, 0, 0) + question + b'\0' + struct.pack('!HH', qtype, 1)


def exchange(port, name, transport='udp', qtype=1, source='127.0.0.1', *, edns_version=None):
    wire = request(name, qtype)
    if edns_version is not None:
        wire = wire[:10] + struct.pack('!H', 1) + wire[12:] + struct.pack('!BHHIH', 0, 41, 1232, edns_version << 16, 0)
    tcp = transport == 'tcp'
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM if tcp else socket.SOCK_DGRAM) as sock:
        sock.bind((source, 0))
        sock.settimeout(3)
        sock.connect(('127.0.0.1', port))
        sock.sendall(struct.pack('!H', len(wire)) + wire if tcp else wire)
        if tcp:
            with sock.makefile('rb') as stream:
                reply = stream.read(int.from_bytes(stream.read(2), 'big'))
        else:
            reply = sock.recv(4096)
    response = dns_message(reply, probe=True)
    assert int.from_bytes(wire[:2], 'big') == response['dns_id']
    assert response['response'] and response['domain'] == name.lower() + '.' and response['qtype'] == qtype
    return response


def free_port():
    with socket.socket() as stream, socket.socket(type=socket.SOCK_DGRAM) as datagram:
        stream.bind(('127.0.0.1', 0))
        port = stream.getsockname()[1]
        datagram.bind(('127.0.0.1', port))
        return port


class Authority(socketserver.BaseRequestHandler):
    def handle(self):
        wire, sock = self.request
        query = dns_message(wire)
        name = query['domain']
        self.server.calls[name] += 1
        ident, qtype = query['dns_id'], query['qtype']
        address = {
            1: socket.inet_pton(socket.AF_INET, '192.0.2.123'),
            28: socket.inet_pton(socket.AF_INET6, '2001:db8::123'),
            16: b'\x02ok',
            65: b'\0\1\0',  # priority 1, root target, no parameters
        }.get(qtype, b'')
        code = 5 if name == 'upstream-refusal.example.test.' else 0
        answer = (struct.pack('!HHHIH', 0xc00c, qtype, 1, 360, len(address)) + address) if not code and address else b''
        response = struct.pack('!6H', ident, 0x8180 | code, 1, bool(answer), 0, 0) + wire[12:] + answer
        sock.sendto(response, self.client_address)


@contextmanager
def start(binary, config, run, state, port, wait_dns=True):
    env = {**os.environ, 'LOVESTDNS_FILTER_STATE': str(state / 'dns-filter'), 'LOVESTDNS_FILTER_RUN': str(run)}
    path = run / 'mosdns.log'
    with path.open('wb') as output:
        process = subprocess.Popen([str(binary), 'start', '-d', str(run), '-c', str(config)],
                                   env=env, stdout=output, stderr=subprocess.STDOUT)
        try:
            if wait_dns:
                wait(lambda: exchange(port, 'ready.example.test')['rcode'] == 0 and process.poll() is None)
            yield process
        except BaseException:
            sys.stderr.write(path.read_text(encoding='utf-8', errors='replace'))
            raise
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(4)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def config_file(run, port, upstream):
    file = run / 'mosdns.yaml'
    file.write_text(f'''
log:
  level: error
plugins:
  - tag: upstream
    type: forward
    args:
      allowcode: 23
      upstreams:
        - addr: udp://127.0.0.1:{upstream}
  - tag: check_cache
    type: sequence
    args:
      - exec: cache 2048
      - matches: has_wanted_ans
        exec: ok
      - exec: $upstream
  - tag: udp_server
    type: udp_server
    args:
      entry: check_cache
      listen: 127.0.0.1:{port}
  - tag: tcp_server
    type: tcp_server
    args:
      entry: check_cache
      listen: 127.0.0.1:{port}
''', encoding='utf-8')
    return file


def check_deadlines(binary):
    """Real UDP/TCP server, two private upstreams, no network dependencies."""
    class Probe(Authority):
        def handle(self):
            wire, sock = self.request
            query = dns_message(wire)
            if query['domain'] == 'slow.example.test.':
                time.sleep(.75)
            if query['domain'] == 'negative.example.test.':
                self.server.calls[query['domain']] += 1
                sock.sendto(struct.pack('!6H', query['dns_id'], 0x8183, 1, 0, 0, 0) + wire[12:], self.client_address)
                return
            super().handle()

    with (tempfile.TemporaryDirectory(prefix='ldcheck-') as directory,
          socketserver.ThreadingUDPServer(('127.0.0.1', 0), Probe) as probe,
          socketserver.UDPServer(('127.0.0.1', 0), Authority) as target):
        work = Path(directory)
        for server in (probe, target):
            server.calls = Counter()
            threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            for budget in (0, 300, 500):
                port = free_port()
                config = config_file(work, port, probe.server_address[1])
                text = config.read_text()
                rule = (f'      - matches: suite_check_timeout {budget}\n        exec: goto f_force_forward_list\n'
                        if budget else '')
                text = text[:text.index('  - tag: check_cache')] + f"""  - tag: force_forward
    type: forward
    args:
      upstreams:
        - addr: udp://127.0.0.1:{target.server_address[1]}
  - tag: f_force_forward_list
    type: sequence
    args:
      - exec: $force_forward
  - tag: try_auto_check
    type: sequence
    args:
      - exec: $forward_unbound
{rule}""" + text[text.index('  - tag: udp_server'):]
                config.write_text(text.replace('tag: upstream', 'tag: forward_unbound').replace(
                    'entry: check_cache', 'entry: try_auto_check'), encoding='utf-8')
                target.calls.clear()
                with start(binary, config, work, work, port):
                    for transport in ('udp', 'tcp'):
                        assert exchange(port, 'version.example.test', transport, edns_version=1)['rcode'] == 16
                        assert exchange(port, 'negative.example.test', transport)['rcode'] == 3
                        assert exchange(port, 'normal.example.test', transport)['answer_count'] == 1
                    assert not probe.calls['version.example.test.'] and not target.calls
                    start_time = time.monotonic()
                    assert exchange(port, 'slow.example.test')['answer_count'] == 1
                    ms = round(1000 * (time.monotonic() - start_time))
                    assert target.calls['slow.example.test.'] == int(bool(budget))
                    assert ms >= (budget or 750) - 10
                    print(f'PASS UDP/TCP BADVERS, NXDOMAIN, normal answer, check budget={budget}, elapsed={ms}ms')
        finally:
            probe.shutdown()
            target.shutdown()


def simulate(manager, action, **payload):
    job = manager.submit({'action': action, 'revision': manager.store.revision(), **payload})
    manager.step()
    state = manager.status()
    return state, next(item for item in state['jobs'] if item['id'] == job['id'])


def apply(manager, action, **payload):
    state, job = simulate(manager, action, **payload)
    assert job['phase'] == 'succeeded', job
    return state


def benchmark(port, count):
    exchange(port, 'warm.example.test')
    samples = []
    start_time = time.perf_counter()
    for _ in range(count):
        started = time.perf_counter()
        assert exchange(port, 'warm.example.test')['rcode'] == 0
        samples.append((time.perf_counter() - started) * 1000)
    quantiles = statistics.quantiles(samples, n=100, method='inclusive')
    return {'samples': count, 'qps': round(count / (time.perf_counter() - start_time), 1),
            'p95_ms': round(quantiles[94], 3), 'p99_ms': round(quantiles[98], 3)}


def cache_benchmark(binary, count):
    """Compare unique queries with a warm name, using a private loopback authority."""
    with tempfile.TemporaryDirectory(prefix='ldbench-') as directory:
        work = Path(directory)
        with socketserver.UDPServer(('127.0.0.1', 0), Authority) as server:
            server.calls = Counter()
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                port = free_port()
                config = config_file(work, port, server.server_address[1])
                with start(binary, config, work, work, port, wait_dns=False) as proc:
                    wait(lambda: proc.poll() is None and exchange(port, 'ready.example.test')['rcode'] == 0, timeout=15)
                    warm = benchmark(port, count)
                    samples = []
                    for i in range(count):
                        started = time.perf_counter()
                        answer = exchange(port, f'{i}.cold.example.test')
                        if answer['addresses'] != ['192.0.2.123']:
                            raise ValueError('Unexpected loopback answer')
                        samples.append((time.perf_counter() - started) * 1000)
                    quantiles = statistics.quantiles(samples, n=100, method='inclusive')
                    cold = sum(n for key, n in server.calls.items() if key.endswith('.cold.example.test.'))
                    if cold != count or server.calls['warm.example.test.'] != 1:
                        raise ValueError('Unexpected cold/warm authority counts')
                    return {'warm': warm, 'cold': {'samples': count, 'p95_ms': round(quantiles[94], 3),
                            'p99_ms': round(quantiles[98], 3)}, 'warm_authority_calls': 1, 'cold_authority_calls': cold}
            finally:
                server.shutdown()
                thread.join()


def rss_kib(pid):
    values = Path(f'/proc/{pid}/status').read_text().splitlines()
    return int(next(row for row in values if row.startswith('VmRSS:')).split()[1])


def reference(binary):
    # The reference detects the QNAME decision from reaching the authority.
    # AdGuard Home's response mode is independent of its matching syntax.
    with tempfile.TemporaryDirectory(prefix='ldf-adg-') as directory:
        work = Path(directory)
        server = socketserver.UDPServer(('127.0.0.1', 0), Authority)
        server.calls = Counter()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = free_port()
        config = work / 'AdGuardHome.yaml'
        config.write_text(json.dumps({
            'schema_version': 34, 'http': {'address': f'127.0.0.1:{free_port()}'},
            'dns': {'bind_hosts': ['127.0.0.1'], 'port': port, 'upstream_dns': [f'127.0.0.1:{server.server_address[1]}'],
                    'fallback_dns': [], 'use_private_ptr_resolvers': False, 'cache_enabled': False, 'cache_size': 4096,
                    'ratelimit': 0},
            'filtering': {'protection_enabled': True, 'filtering_enabled': True, 'blocking_mode': 'nxdomain',
                          'filters_update_interval': 0},
            'clients': {'runtime_sources': {'whois': False, 'rdns': False}},
            'filters': [], 'whitelist_filters': [], 'user_rules': FILTERS.splitlines(),
        }), encoding='utf-8')
        try:
            version = subprocess.check_output([str(binary), '--version'], text=True).strip()
            assert version == 'AdGuard Home, version v0.107.76'
            log = work / 'reference.log'
            with log.open('wb') as output:
                process = subprocess.Popen([str(binary), '-c', str(config), '-w', str(work), '--no-check-update',
                                            '--no-permcheck'], stdout=output, stderr=subprocess.STDOUT)
                try:
                    wait(lambda: exchange(port, 'ready.example.test')['rcode'] == 0)
                    expected = {
                        **FRAGMENT_CASES,
                        'exact.example.test': True, 'sub.exact.example.test': False,
                        'ads.example.test': True, 'img.ads.example.test': True, 'badads.example.test': False,
                        'ok.ads.example.test': False, 'child.ok.ads.example.test': False,
                        'hosts.example.test': True, 'child.hosts.example.test': False, 'ipv6hosts.example.test': True,
                    }
                    decisions = {}
                    for transport in ('udp', 'tcp'):
                        for name, block in expected.items():
                            before = server.calls[name + '.']
                            answer = exchange(port, name, transport)
                            assert (server.calls[name + '.'] == before) == block, (transport, name, block, answer)
                            decisions[f'{transport}:{name}'] = 'block' if block else 'pass'
                    return {'reference': version, 'decisions': decisions}
                except BaseException:
                    sys.stderr.write(log.read_text(encoding='utf-8', errors='replace'))
                    raise
                finally:
                    if process.poll() is None:
                        process.terminate()
                    process.wait(timeout=5)
        finally:
            server.shutdown()
            server.server_close()


def routing_cases(binary, work, recorder, upstream):
    """Exercise compiled goto/jump targets and actual UDP exchanges, offline."""
    cases = [
        ('f_force_forward_list', 'force_forward', 'custom_forward', 'force_forward_list'),
        ('try_auto_check', 'force_forward', 'custom_forward', 'auto_forward'),
        ('f_global_mark', 'force_forward', 'custom_forward', 'auto_forward'),
        ('try_cn_fall', 'cn_test', 'cn_fallback', 'cn_fallback'),
        ('try_cn_fall', 'cn_test', 'unbound_raw', 'cn_fallback'),
        ('main_sequence', 'local_unbound_fall', 'unbound_raw', 'cn_local'),
        ('not_a_aaaa', 'local_unbound', 'unbound_raw', 'non_a_aaaa'),
        ('f_local_unbound', 'local_unbound', 'unbound_raw', 'force_recurse_list'),
        ('f_force_dnscrypt_list', 'forward_unbound', 'unbound_forward', 'force_dnscrypt_list'),
        ('f_force_dnscrypt_list', 'forward_dnscrypt', 'dnscrypt', 'force_dnscrypt_list'),
        ('f_force_dnscrypt_list', 'forward_unbound', 'unbound_forward', 'overseas_fallback'),
        ('f_force_dnscrypt_list', 'forward_dnscrypt', 'dnscrypt', 'global_mark'),
        ('suite_zone_fixture', 'suite_zone_fixture_forward', 'other_upstream', 'custom_mod'),
    ]
    old = os.environ.get('INTERNAL_PORT_BASE')
    samples = []
    try:
        for i, (seq, tag, route, trigger) in enumerate(cases):
            offset = {'unbound_raw': 0, 'unbound_forward': 3, 'dnscrypt': 1}.get(route, 10)
            os.environ['INTERNAL_PORT_BASE'] = str(upstream - offset)
            port = free_port()
            config = config_file(work, port, upstream)
            text = config.read_text().replace('tag: upstream', 'tag: ' + tag)
            steps = f"""  - tag: {seq}
    type: sequence
    args:
      - exec: ${tag}
"""
            if seq == 'f_force_dnscrypt_list':
                seq = 'f_global_mark' if trigger == 'global_mark' else 'main_sequence'
                steps += f"""  - tag: force_dnscrypt_list
    type: domain_set
    args:
      exps: ["domain:forced.example.test"]
  - tag: {seq}
    type: sequence
    args:
      - matches: qname $force_dnscrypt_list
        exec: goto f_force_dnscrypt_list
      - exec: goto f_force_dnscrypt_list
"""
            if seq == 'try_auto_check':
                steps = f"""  - tag: f_force_forward_list
    type: sequence
    args:
      - exec: drop_resp
      - exec: $force_forward
  - tag: try_auto_check
    type: sequence
    args:
      - exec: $forward_unbound
      - exec: goto f_force_forward_list
"""
                steps = f"""  - tag: forward_unbound
    type: forward
    args:
      upstreams:
        - addr: udp://127.0.0.1:{upstream}
""" + steps
            text = text.replace('  - tag: check_cache', steps + '  - tag: check_cache')
            config.write_text(text.replace('$upstream', ('goto ' if i % 2 else 'jump ') + seq))
            with start(binary, config, work, work, port) as core:
                recorder.configure(True)
                assert recorder.core_events.renew([{'component': 'mosdns', 'pid': core.pid}], recorder.generation)
                name = f'path-{i}.forced.example.test' if trigger == 'force_dnscrypt_list' else f'path-{i}.example.test'
                assert exchange(port, name, qtype=16 if seq == 'not_a_aaaa' else 1)['rcode'] == 0
                trace = wait(lambda: recorder.store.recent(exact=name)['events'])[0]['resolution']
                assert trace['route'] == route and trace.get('trigger') == trigger, (seq, trace)
                expected_keys = {'route', 'trigger', 'upstream_ms', 'response_origin'}
                if seq == 'try_auto_check':
                    expected_keys.update({'auto_check_ms', 'check_result'})
                if route == 'unbound_raw' and tag == 'cn_test':
                    expected_keys.add('raw_wait_ms')
                assert set(trace) == expected_keys, (seq, trace)
                assert trace['response_origin'] == 'upstream'
                samples.append(trace)
            (work / 'dns-filter.sock').unlink(missing_ok=True)
        return samples
    finally:
        if old is None:
            os.environ.pop('INTERNAL_PORT_BASE', None)
        else:
            os.environ['INTERNAL_PORT_BASE'] = old


def verify(binary, baseline, blocklist, queries):
    with tempfile.TemporaryDirectory(prefix='ldf-') as directory:
        work = Path(directory)
        recorder = Recorder(work, work)
        recorder.core_events.start()
        assert recorder.core_events.listener, 'private event socket unavailable'
        writer = threading.Thread(target=recorder.write_loop, daemon=True)
        writer.start()
        server = socketserver.UDPServer(('127.0.0.1', 0), Authority)
        server.calls = Counter()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = free_port()
        config = config_file(work, port, server.server_address[1])
        feed = ['! fixture\n||adnet.example.test^\n@@||pass.adnet.example.test^\n']
        manager = FilterManager(work, work, downloader=lambda _: feed[0])
        report = {'platform': platform.platform(), 'timing': {}, 'filter_source': 'real resolver listener'}
        try:
            if baseline:
                with start(baseline, config, work, work, port):
                    before = exchange(port, 'ads.example.test')['rcode']
                    assert before == 0
                    if queries:
                        report['timing']['frozen_source_baseline'] = benchmark(port, queries)
            with start(binary, config, work, work, port) as core:
                wait(lambda: core_call(work, 'status'))
                if queries:
                    report['timing']['disabled'] = {**benchmark(port, queries), 'rss_kib': rss_kib(core.pid)}
                for transport in ('udp', 'tcp'):
                    assert exchange(port, 'ads.example.test', transport)['rcode'] == 0
                upstream_before = server.calls['ads.example.test.']
                state = apply(manager, 'preview', name='Controlled DNS list', url='https://example.test/rules', interval=0)
                state = apply(manager, 'apply_preview', preview=state['draft']['id'], partial=False)
                started = time.perf_counter()
                assert (state['block_mode'], state['block_ttl']) == ('zero_ip', 300)
                state = apply(manager, 'configure', enabled=True, local_rules=FILTERS, block_mode='refused', block_ttl=300)
                small_apply_ms = round((time.perf_counter() - started) * 1000, 2)
                original_revision = state['revision']
                assert state['live_revision'] == original_revision and state['live_enabled']
                for transport in ('udp', 'tcp'):
                    for qtype in (1, 28, 16, 65):
                        assert exchange(port, 'ADS.example.test', transport, qtype)['rcode'] == 5
                    for name, block in FRAGMENT_CASES.items():
                        assert exchange(port, name, transport)['rcode'] == (5 if block else 0), name
                    for name in ('exact.example.test', 'a.ads.example.test', 'hosts.example.test', 'ipv6hosts.example.test'):
                        assert exchange(port, name, transport)['rcode'] == 5
                    for name in ('sub.exact.example.test', 'badads.example.test', 'ok.ads.example.test',
                                 'child.ok.ads.example.test', 'child.hosts.example.test'):
                        assert exchange(port, name, transport)['rcode'] == 0
                assert server.calls['ads.example.test.'] == upstream_before
                if queries:
                    report['timing']['small'] = {**benchmark(port, queries), 'rss_kib': rss_kib(core.pid), 'apply_ms': small_apply_ms}

                recorder.configure(True)
                endpoints = [{'component': 'mosdns', 'pid': core.pid}]
                epoch = recorder.core_events.renew(endpoints, recorder.generation)
                assert epoch
                with ThreadPoolExecutor(max_workers=4) as clients:
                    results = [clients.submit(exchange, port, 'adnet.example.test', transport, 1, source)
                               for transport in ('udp', 'tcp') for source in ('127.0.0.1', '127.0.0.2')]
                    assert all(task.result()['rcode'] == 5 for task in results)
                # Identical DNS IDs on a single pipelined stream stay distinct.
                wire = request('adnet.example.test')
                frame = struct.pack('!H', len(wire)) + wire
                with socket.create_connection(('127.0.0.1', port), timeout=3) as conn, conn.makefile('rb') as stream:
                    conn.sendall(frame + frame)
                    for _ in range(2):
                        assert dns_message(stream.read(int.from_bytes(stream.read(2), 'big')))['rcode'] == 5
                assert exchange(port, 'upstream-refusal.example.test')['rcode'] == 5
                persisted = wait(lambda: (data if len((data := recorder.store.recent()['events'])) == 7 else None))
                blocked = [event for event in persisted if event['filter']['action'] == 'block']
                assert len(blocked) == len({event['id'] for event in blocked}) == 6
                assert {event['source_ip'] for event in blocked} == {'127.0.0.1', '127.0.0.2'}
                assert {event['transport'] for event in blocked} == {'udp', 'tcp'}
                assert all(event['filter']['source'] == 'Controlled DNS list' and event['filter']['revision'] == original_revision
                           for event in blocked)
                natural = next(event for event in persisted if event['domain'] == 'upstream-refusal.example.test.')
                assert natural['rcode'] == 'REFUSED' and natural['filter']['action'] == 'pass'
                assert all('resolution' not in item for item in blocked)
                assert natural['resolution']['route'] == 'other_upstream'
                assert natural['resolution']['upstream_ms'] >= 0
                assert exchange(port, 'evidence.example.test', 'udp')['rcode'] == 0
                assert exchange(port, 'evidence.example.test', 'tcp')['rcode'] == 0
                def traces():
                    rows = [item['resolution'] for item in recorder.store.recent()['events']
                            if item['domain'] == 'evidence.example.test.']
                    return rows if len(rows) == 2 else None
                traces_seen = wait(traces)
                assert {item['route'] for item in traces_seen} == {'mosdns_cache', 'other_upstream'}
                assert server.calls['evidence.example.test.'] == 1

                feed[0] = '@@||ads.example.test^$client=192.0.2.4\n||different.example.test^'
                _, failed = simulate(manager, 'refresh', id=state['sources'][0]['id'])
                assert failed['phase'] == 'failed' and manager.store.revision() == original_revision
                assert exchange(port, 'adnet.example.test')['rcode'] == 5
                state = apply(manager, 'allow', domain='adnet.example.test', mode='temporary')
                assert 590 <= state['allow']['adnet.example.test'] - time.time() <= 600
                assert exchange(port, 'adnet.example.test')['addresses'] == ['192.0.2.123']
                assert exchange(port, 'sub.adnet.example.test')['rcode'] == 5
                model = manager.store.model(state['revision'])
                model['allow']['adnet.example.test'] = int(time.time()) + 2
                activated = manager.store.apply(state['revision'], model)
                assert exchange(port, 'adnet.example.test', 'tcp')['rcode'] == 0
                wait(lambda: exchange(port, 'adnet.example.test')['rcode'] == 5, timeout=4)
                assert manager.store.revision() == activated
                assert all(event['filter']['rule'] == '||adnet.example.test^' for event in blocked)
                assert any(event['filter']['revision'] == original_revision for event in recorder.store.recent(decision='block')['events'])

                feed[0] = ('single.adnet.example.test\n||safe.adnet.example.test^\n'
                           '@@||exception.adnet.example.test^\n||conditional.adnet.example.test^$client=127.0.0.1')
                state = apply(manager, 'preview', name='Controlled allow list', url='https://example.test/allow',
                              interval=0, type='allow')
                assert state['draft']['parse']['scopes'] == {'allow_exact': 1, 'allow_suffix': 2}
                assert state['draft']['parse']['unsupported'] == 1
                state = apply(manager, 'apply_preview', preview=state['draft']['id'], partial=True)
                allow_source = state['sources'][-1]['id']
                active_allow = state['revision']
                whitelist_cases = {
                    'single.adnet.example.test': 0, 'child.single.adnet.example.test': 5,
                    'safe.adnet.example.test': 0, 'child.safe.adnet.example.test': 0,
                    'unsafe.adnet.example.test': 5, 'exception.adnet.example.test': 0,
                    'child.exception.adnet.example.test': 0, 'conditional.adnet.example.test': 5,
                }
                for transport in ('udp', 'tcp'):
                    for name, code in whitelist_cases.items():
                        assert exchange(port, name, transport)['rcode'] == code, (transport, name)
                proof = manager.check('child.safe.adnet.example.test')
                assert (proof['action'], proof['source_id'], proof['source'], proof['rule'], proof['revision']) == (
                    'allow', allow_source, 'Controlled allow list', '||safe.adnet.example.test^', active_allow)
                allowed = wait(lambda: [event for event in recorder.store.recent()['events']
                                        if event['filter'].get('source_id') == allow_source])
                assert all(event['filter']['revision'] == active_allow and event['filter']['action'] == 'allow'
                           for event in allowed)
                feed[0] = '@@||conditional.adnet.example.test^$client=127.0.0.1\n||replacement.adnet.example.test^'
                state, failed = simulate(manager, 'refresh', id=allow_source)
                assert failed['phase'] == 'failed' and state['revision'] == active_allow
                assert state['draft']['source_id'] == allow_source
                assert exchange(port, 'child.safe.adnet.example.test')['rcode'] == 0
                assert exchange(port, 'conditional.adnet.example.test')['rcode'] == 5
                state = apply(manager, 'subscription', id=allow_source, enabled=False, remove=False, interval=0)
                assert exchange(port, 'child.safe.adnet.example.test')['rcode'] == 5
                state = apply(manager, 'subscription', id=allow_source, enabled=True, remove=False, interval=0)
                assert exchange(port, 'child.safe.adnet.example.test')['rcode'] == 0
                feed[0] = '||safe.adnet.example.test^'
                state = apply(manager, 'preview', name='Second allow list', url='https://example.test/second',
                              interval=0, type='allow')
                state = apply(manager, 'apply_preview', preview=state['draft']['id'], partial=False)
                replacement = state['sources'][-1]['id']
                state = apply(manager, 'allow', domain='safe.adnet.example.test', mode='permanent')
                state = apply(manager, 'subscription', id=allow_source, enabled=True, remove=True, interval=0)
                assert exchange(port, 'single.adnet.example.test')['rcode'] == 5
                assert exchange(port, 'safe.adnet.example.test')['rcode'] == 0
                assert manager.check('safe.adnet.example.test')['source'] == '本地精确放行'
                assert manager.check('child.safe.adnet.example.test')['source_id'] == replacement
                state = apply(manager, 'allow', domain='safe.adnet.example.test', mode='remove')
                assert manager.check('safe.adnet.example.test')['source_id'] == replacement
                report['allow_subscription'] = {'checks_per_transport': len(whitelist_cases),
                                                'historical_provenance': len(allowed),
                                                'failed_refresh_preserved': True, 'overlap_preserved': True}

                for mode, ttl in [('zero_ip', 0), ('nxdomain', 73), ('zero_ip', 86400)]:
                    state = apply(manager, 'configure', enabled=True, local_rules=FILTERS, block_mode=mode, block_ttl=ttl)
                    assert state['live_revision'] == state['revision']
                    recorder.core_events.renew(endpoints, recorder.generation)
                    for transport in ('udp', 'tcp'):
                        for kind in (1, 28, 16, 65):
                            answer = exchange(port, 'ads.example.test', transport, kind)
                            assert answer['rcode'] == (3 if mode == 'nxdomain' else 0)
                            if mode == 'zero_ip' and kind in (1, 28):
                                assert answer['addresses'] == (['0.0.0.0'] if kind == 1 else ['::'])
                                assert answer['answer_count'] == 1 and answer['answer_ttl'] == ttl
                            else:
                                assert answer['answer_count'] == 0 and answer['authority_count'] == 1
                                assert answer['soa_ttl'] == answer['soa_minimum'] == ttl
                        assert exchange(port, 'child.safe.adnet.example.test', transport)['addresses'] == ['192.0.2.123']
                    assert server.calls['ads.example.test.'] == upstream_before
                    def mode_hits():
                        return [row for row in recorder.store.recent(decision='block')['events']
                                if row['filter']['revision'] == state['revision']]
                    wait(lambda: len(mode_hits()) == 8)
                    assert all(row['rcode'] == ('NXDOMAIN' if mode == 'nxdomain' else 'NOERROR')
                               and row['domain'] == 'ads.example.test.' for row in mode_hits())
                state = apply(manager, 'configure', enabled=True, local_rules=FILTERS, block_mode='refused', block_ttl=86400)
                assert core_call(work, 'status')['pid'] == core.pid
                report['block_responses'] = {'udp_tcp_queries': 24, 'ttl_seconds': [0, 73, 86400]}

                recorder.request({'operation': 'clear'})
                recorder.core_events.renew(endpoints, recorder.generation)
                assert not recorder.store.recent()['events']
                recorder.configure(False)
                assert exchange(port, 'adnet.example.test')['rcode'] == 5
                time.sleep(.15)
                assert not recorder.store.recent()['events']
                report['wire'] = {'blocked_with_evidence': len(blocked), 'natural_refused_is_pass': True,
                                  'upstream_calls_for_warm_blocked_name': server.calls['ads.example.test.'] - upstream_before,
                                  'temporary_allow_seconds': 600, 'expiry_exercised_seconds': 2}

                if queries:
                    feed[0] = '\n'.join(f'||{i:06d}.bulk.example.test^' for i in range(125000))
                    old_source = state['sources'][0]
                    started = time.perf_counter()
                    state = apply(manager, 'refresh', id=old_source['id'])
                    report['timing']['large'] = {**benchmark(port, queries), 'rss_kib': rss_kib(core.pid),
                                                   'apply_ms': round((time.perf_counter() - started) * 1000, 2),
                                                   'rule_count': state['rules']}
                    assert exchange(port, '99999.bulk.example.test')['rcode'] == 0  # leading zero is significant
                    assert exchange(port, '099999.bulk.example.test')['rcode'] == 5
                    assert core_call(work, 'status')['pid'] == core.pid
            (work / 'dns-filter.sock').unlink(missing_ok=True)
            with start(binary, config, work, work, port):
                assert core_call(work, 'status')['revision'] == manager.store.revision()
                assert exchange(port, 'ads.example.test')['rcode'] == 5
                assert manager.check('child.safe.adnet.example.test')['source_id'] == replacement
                for transport in ('udp', 'tcp'):
                    assert exchange(port, 'child.safe.adnet.example.test', transport)['rcode'] == 0
                if not queries:
                    assert exchange(port, 'adnet.example.test')['rcode'] == 5
            (work / 'core-env.json').write_text('{"CNAUTO":"no"}', encoding='utf-8')
            assert manager.status()['mode'] == 'recursive' and not manager.status()['available']
            report['restart_preserved_version'] = True
            (work / 'dns-filter.sock').unlink(missing_ok=True)
            report['routing_cases'] = routing_cases(binary, work, recorder, server.server_address[1])
            check_cn_arbitration(binary)
        finally:
            recorder.stop()
            writer.join(timeout=5)
            recorder.store.close()
            server.shutdown()
            server.server_close()
        if blocklist:
            raw = blocklist.read_bytes()
            _, parsed = parse(raw.decode('utf-8-sig'))
            parsed.pop('issues')
            report['public_list'] = {'sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw), **parsed}
        return report


def check_cn_arbitration(binary):
    """Verify B1 NXDOMAIN consensus, B2 single-Raw stagger, SERVFAIL semantics and cache drop_resp."""
    from dns_lab import encode_name, parse as parse_wire, soa_record

    def build_reply(wire, rcode, *, addr=None, cname=None, soa_zone=None, soa_class=1):
        query = dns_message(wire)
        ident, qtype = query['dns_id'], query['qtype']
        ans, an, auth, ns = b'', 0, b'', 0
        if cname:
            target = encode_name(cname)
            ans += b'\xc0\x0c' + struct.pack('!HHIH', 5, 1, 60, len(target)) + target
            an += 1
        if addr and qtype == 1:
            raw_ip = socket.inet_pton(socket.AF_INET, addr)
            ans += b'\xc0\x0c' + struct.pack('!HHIH', 1, 1, 60, len(raw_ip)) + raw_ip
            an += 1
        if soa_zone:
            auth = soa_record(soa_zone, ttl=60, minimum=60)
            if soa_class != 1:
                # Patch RR CLASS right after owner wire name and type (2 bytes).
                owner_len = len(encode_name(soa_zone))
                auth = auth[:owner_len + 2] + struct.pack('!H', soa_class) + auth[owner_len + 4:]
            ns = 1
        return struct.pack('!6H', ident, 0x8180 | rcode, 1, an, ns, 0) + wire[12:] + ans + auth

    class MockServer(socketserver.ThreadingUDPServer):
        daemon_threads = True

    def make_upstream(handler_fn):
        class H(socketserver.BaseRequestHandler):
            def handle(self):
                wire, sock = self.request
                q = dns_message(wire)
                self.server.calls[q['domain']] += 1
                reply = handler_fn(q, wire)
                if reply is not None:
                    try:
                        sock.sendto(reply, self.client_address)
                    except OSError:
                        pass
        srv = MockServer(('127.0.0.1', 0), H)
        srv.calls = Counter()
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv

    def raw_handler(q, wire):
        d = q['domain']
        if d == 'ready.example.test.' or d == 'fast.cn.test.':
            return build_reply(wire, 0, addr='192.0.2.10')
        if d == 'slowraw.cn.test.':
            time.sleep(.25)
            return build_reply(wire, 0, addr='192.0.2.10')
        if d == 'nx.cn.test.':
            time.sleep(.9)
            return build_reply(wire, 3, cname='dead.cdn.test.', soa_zone='cdn.test.')
        if d == 'chsoa.cn.test.':
            time.sleep(.15)
            return build_reply(wire, 0, addr='192.0.2.55')
        if d == 'unmarked.other.test.':
            time.sleep(.08)
            return build_reply(wire, 0, addr='192.0.2.44')
        if d == 'allfail.cn.test.':
            return build_reply(wire, 2)
        if d == 'silent.cn.test.':
            return None
        if d == 'residual.other.test.':
            # First query returns NODATA (cached); second returns SERVFAIL (cn_test leaves qCtx.R() untouched).
            if raw_srv.calls[d] == 1:
                return build_reply(wire, 0, soa_zone='other.test.')
            return build_reply(wire, 2)
        return build_reply(wire, 0, addr='192.0.2.10')

    def pub_handler(q, wire):
        d = q['domain']
        if d == 'slowraw.cn.test.':
            return build_reply(wire, 0, addr='192.0.2.20')
        if d in ('nx.cn.test.', 'unmarked.other.test.'):
            time.sleep(.01)
            return build_reply(wire, 3, cname='dead.cdn.test.', soa_zone='cdn.test.')
        if d == 'chsoa.cn.test.':
            time.sleep(.01)
            return build_reply(wire, 3, soa_zone='cn.test.', soa_class=3)
        if d == 'allfail.cn.test.':
            return build_reply(wire, 2)
        if d == 'silent.cn.test.':
            return None
        if d == 'residual.other.test.':
            return build_reply(wire, 2)
        return build_reply(wire, 0, addr='192.0.2.20')

    def overseas_handler(q, wire):
        return build_reply(wire, 0, addr='192.0.2.88')

    raw_srv = make_upstream(raw_handler)
    pub1 = make_upstream(pub_handler)
    pub2 = make_upstream(pub_handler)
    overseas_srv = make_upstream(overseas_handler)
    old_base = os.environ.get('INTERNAL_PORT_BASE')
    try:
        os.environ['INTERNAL_PORT_BASE'] = str(raw_srv.server_address[1])
        with tempfile.TemporaryDirectory(prefix='ldcn-') as directory:
            work = Path(directory)
            port = free_port()
            cfg = work / 'mosdns.yaml'
            cfg.write_text(f'''
log:
  level: error
plugins:
  - tag: cn_mark
    type: domain_set
    args:
      exps:
        - "domain:cn.test"
  - tag: cn_test
    type: forward
    args:
      concurrent: 3
      qtime: 25
      upstreams:
        - addr: "udp://127.0.0.1:{raw_srv.server_address[1]}"
        - addr: "udp://127.0.0.1:{pub1.server_address[1]}"
        - addr: "udp://127.0.0.1:{pub2.server_address[1]}"
  - tag: overseas
    type: forward
    args:
      allowcode: 23
      upstreams:
        - addr: "udp://127.0.0.1:{overseas_srv.server_address[1]}"
  - tag: accept
    type: sequence
    args:
      - exec: ok
  - tag: main_sequence
    type: sequence
    args:
      - matches: qname $cn_mark
        exec: suite_mark_cn
      - exec: $cn_test
      - matches: qname $cn_mark
        exec: goto accept
      - matches: rcode 0
        exec: goto accept
      - exec: $overseas
      - exec: goto accept
  - tag: check_cache
    type: sequence
    args:
      - exec: cache 1024
      - matches: has_wanted_ans
        exec: goto accept
      - exec: drop_resp
      - exec: jump main_sequence
  - tag: udp_server
    type: udp_server
    args:
      entry: check_cache
      listen: 127.0.0.1:{port}
''', encoding='utf-8')

            def raw_udp_query(name):
                wire = request(name, 1)
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                    s.settimeout(3)
                    s.connect(('127.0.0.1', port))
                    s.send(wire)
                    return parse_wire(s.recv(4096))

            with start(binary, cfg, work, work, port):
                # 1. Fast Raw (<25ms): zero public calls!
                r_fast = raw_udp_query('fast.cn.test')
                assert r_fast['rcode'] == 0 and raw_srv.calls['fast.cn.test.'] == 1
                assert pub1.calls['fast.cn.test.'] == 0 and pub2.calls['fast.cn.test.'] == 0

                # 2. Slow Raw (>25ms): Raw sent ONCE, publics win!
                r_slow = raw_udp_query('slowraw.cn.test')
                assert r_slow['rcode'] == 0 and r_slow['answers'][0]['value'] == '192.0.2.20'
                assert raw_srv.calls['slowraw.cn.test.'] == 1

                # 3. CN-marked credible NXDOMAIN consensus early-stops slow Raw and preserves CNAME+SOA!
                t0 = time.monotonic()
                r_nx = raw_udp_query('nx.cn.test')
                elapsed_ms = (time.monotonic() - t0) * 1000
                assert r_nx['rcode'] == 3 and elapsed_ms < 450, (r_nx, elapsed_ms)
                assert any(a['type'] == 5 and a['value'] == 'dead.cdn.test' for a in r_nx['answers']), r_nx
                assert any(a['type'] == 6 and a['name'] == 'cdn.test' for a in r_nx['authority']), r_nx

                # 4. Unmarked domain does NOT early-stop on 2 public NXDOMAIN; waits for Raw NOERROR!
                r_unmarked = raw_udp_query('unmarked.other.test')
                assert r_unmarked['rcode'] == 0 and r_unmarked['answers'][0]['value'] == '192.0.2.44', r_unmarked

                # 5. CN-marked total failure returns SERVFAIL (rcode 2), NEVER fake NXDOMAIN!
                r_fail = raw_udp_query('allfail.cn.test')
                assert r_fail['rcode'] == 2, r_fail

                # 6. CH-class SOA from publics must NOT early-stop; Raw NOERROR wins!
                r_ch = raw_udp_query('chsoa.cn.test')
                assert r_ch['rcode'] == 0 and r_ch['answers'][0]['value'] == '192.0.2.55', r_ch

                # 7. Discriminating cache residual regression: unmarked domain caches NODATA on #1;
                #    on #2 cn_test fails (leaving qCtx.R() untouched). WITH drop_resp, rcode 0 does NOT
                #    match stale NODATA so $overseas answers 192.0.2.88; WITHOUT drop_resp it would leak NODATA!
                r_res1 = raw_udp_query('residual.other.test')
                assert r_res1['rcode'] == 0 and r_res1['answers'] == [], r_res1
                r_res2 = raw_udp_query('residual.other.test')
                assert r_res2['rcode'] == 0 and r_res2['answers'] and r_res2['answers'][0]['value'] == '192.0.2.88', r_res2

            # 8. P0-01 regression: parent entry deadline (4.5s) arriving BEFORE QUERY_TIME=6000ms
            #    must still return SERVFAIL (rcode 2), NEVER fake NXDOMAIN!
            old_qt = os.environ.get('QUERY_TIME')
            os.environ['QUERY_TIME'] = '6000ms'
            try:
                with start(binary, cfg, work, work, port):
                    wire = request('silent.cn.test', 1)
                    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                        s.settimeout(7)
                        s.connect(('127.0.0.1', port))
                        s.send(wire)
                        r_dead = parse_wire(s.recv(4096))
                    assert r_dead['rcode'] == 2, r_dead
            finally:
                if old_qt is None:
                    os.environ.pop('QUERY_TIME', None)
                else:
                    os.environ['QUERY_TIME'] = old_qt
            print(f'PASS B1/B2 CN arbitration (early NXDOMAIN={elapsed_ms:.1f}ms, CNAME+SOA intact, CH-SOA rejected, cache drop_resp verified, SERVFAIL on total failure & parent deadline)')
    finally:
        if old_base is None:
            os.environ.pop('INTERNAL_PORT_BASE', None)
        else:
            os.environ['INTERNAL_PORT_BASE'] = old_base
        for srv in (raw_srv, pub1, pub2, overseas_srv):
            srv.shutdown()
            srv.server_close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mosdns', type=Path)
    parser.add_argument('--baseline', type=Path)
    parser.add_argument('--list', type=Path)
    parser.add_argument('--adguard-home', type=Path)
    parser.add_argument('--queries', type=int, default=0)
    parser.add_argument('--benchmark-cache', action='store_true', help='Run only the isolated cold/warm cache benchmark')
    parser.add_argument('--check-deadlines', action='store_true', help='Test EDNS negotiation and check timeouts on loopback')
    args = parser.parse_args()
    if args.check_deadlines:
        if not args.mosdns:
            parser.error('Supply --mosdns')
        check_deadlines(args.mosdns.resolve())
        check_cn_arbitration(args.mosdns.resolve())
        return
    if args.benchmark_cache:
        if not args.mosdns or not 100 <= args.queries <= 100000:
            parser.error('Cache benchmark requires --mosdns and --queries between 100 and 100000')
        print(json.dumps(cache_benchmark(args.mosdns.resolve(), args.queries), sort_keys=True))
        return
    if not args.mosdns and not args.adguard_home:
        parser.error('Supply --mosdns or --adguard-home')
    result = {}
    if args.adguard_home:
        result['adguard_home'] = reference(args.adguard_home.resolve())
    if args.mosdns:
        result.update(verify(args.mosdns.resolve(), args.baseline.resolve() if args.baseline else None, args.list, args.queries))
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == '__main__':
    main()
