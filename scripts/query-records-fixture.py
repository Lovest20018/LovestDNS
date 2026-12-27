"""Loopback browser fixture with synthetic records; never opens a packet socket."""
import json
from pathlib import Path
import runpy
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
fixture = runpy.run_path(str(ROOT / 'scripts/ui-optimization-fixture.py'), run_name='query_fixture')
server = fixture['server']
from flask import jsonify, request
from runtime.query_recorder import Recorder
from runtime.filter_rules import parse
from runtime import source_devices, source_neighbors

recorder = Recorder(server.STATE_DIR, server.RUN_DIR)
controls = {'unavailable': False, 'malformed': False, 'filter_delay': False,
            'filter_failure': False, 'filter_uncertain': False, 'mac_changed': False, 'mac_shared': False,
            'catalog_failure': False}
filter_revision = 'a' * 64
filter_state = {'enabled': True, 'local_rules': '', 'sources': [], 'allow': {}, 'rules': 1,
                'block_mode': 'refused', 'block_ttl': 300,
                'revision': filter_revision, 'mode': 'mosdns', 'available': True, 'live_revision': filter_revision,
                'live_enabled': True, 'draft': None, 'jobs': []}
real_manager = server.runtime_client.manager_request
real_catalog = server.source_device_groups
filter_pending = None
fixture_link = source_neighbors.LanLink(2, 'fixturelan0', bytes.fromhex('020000000001'))


class FixtureNeighbors:
    def __init__(self):
        self.sampled = time.monotonic()

    @staticmethod
    def lookup(ip, _last_query):
        if ip not in {'192.0.2.20', '2001:db8::21'}:
            return 'no_evidence', None
        if controls['mac_shared']:
            return 'shared_or_gateway', None
        mac = '02:00:00:00:00:22' if controls['mac_changed'] and ':' in ip else '02:00:00:00:00:21'
        return 'observed', {'scope': fixture_link.scope, 'interface': fixture_link.name, 'mac': mac,
                            'state': 'reachable', 'confirmed_age': 1, 'local_admin': True, 'confirmable': True}


source_neighbors.supported = lambda: True
source_neighbors.interface_networks = lambda: {fixture_link.name: ['192.0.2.0/24', '2001:db8::/64']}
source_neighbors.sample = lambda _interfaces: FixtureNeighbors()


def manager(operation, payload=None):
    global filter_pending
    if operation == 'filter_status':
        if filter_pending and time.monotonic() >= filter_pending[0]:
            _, job, action = filter_pending
            filter_pending = None
            finish_filter(job, action)
        return filter_state
    if operation == 'filter_check':
        return {'domain': payload, 'action': 'block', 'revision': filter_revision,
                'source': '合成订阅', 'id': 'a' * 24, 'rule': '||128.synthetic-query.example.test^'}
    if operation == 'filter_action':
        if filter_pending:
            raise ValueError('已有过滤任务正在执行')
        job = {'id': uuid.uuid4().hex, 'action': payload['action'], 'phase': 'pending', 'message': ''}
        filter_state['jobs'] = [job, *filter_state['jobs']][:8]
        if controls['filter_delay']:
            filter_pending = time.monotonic() + 2, job, payload
        else:
            finish_filter(job, payload)
        if controls['filter_uncertain']:
            raise RuntimeError('合成过滤任务响应中断')
        return {'id': job['id']}
    value = real_manager(operation, payload) if payload is not None else real_manager(operation)
    if operation == 'capabilities':
        value = {**value, 'dns_filter': True}
    return value


def finish_filter(job, payload):
    if controls['filter_failure']:
        job.update(phase='failed', message='合成过滤任务失败')
        return
    action = payload['action']
    if action == 'configure':
        filter_state.update({key: payload[key] for key in ('enabled', 'local_rules', 'block_mode', 'block_ttl')})
        filter_state['live_enabled'] = payload['enabled']
    elif action == 'allow':
        domain, mode = payload['domain'], payload['mode']
        if mode == 'remove':
            filter_state['allow'].pop(domain, None)
        elif mode == 'permanent' or filter_state['allow'].get(domain, 0) is not None:
            filter_state['allow'][domain] = int(time.time()) + 600 if mode == 'temporary' else None
    elif action == 'preview':
        source_type = payload.get('type', 'block')
        lines = '||ads.example.test^\n||skip.example.test^$dnstype=A'
        if source_type == 'allow':
            lines = 'exact.example.test\n@@||allow.example.test^\n' + lines
        _, parsed = parse(lines, source_type=source_type)
        filter_state['draft'] = {'id': uuid.uuid4().hex, 'source_id': uuid.uuid4().hex, 'name': payload['name'],
                                 'host': 'example.test', 'type': source_type, 'parse': parsed}
    elif action == 'apply_preview':
        assert payload['partial']
        draft = filter_state['draft']
        filter_state['sources'].append({**draft, 'id': draft['source_id'], 'enabled': True,
                                        'interval': 86400, 'updated': int(time.time())})
        filter_state['draft'] = None
    elif action == 'subscription':
        source = next(source for source in filter_state['sources'] if source['id'] == payload['id'])
        if payload['remove']:
            filter_state['sources'].remove(source)
        else:
            source.update(enabled=payload['enabled'], interval=payload['interval'])
    else:
        raise AssertionError(action)
    job.update(phase='succeeded', message='合成过滤任务已应用')


def records(payload):
    if controls['unavailable']:
        raise RuntimeError('合成采集服务不可用')
    if payload['operation'] == 'configure' and payload['enabled'] and not recorder.store.summary()['retained_rows']:
        # Deliberately synthetic documentation addresses. UI tests exercise the
        # real store, filters and API envelope; Linux wire evidence is separate.
        rows = []
        for index in range(130):
            rows.append({'id': f'synthetic-browser:{index}', 'observed_at': time.time() - 130 + index,
                'response_at': time.time() - 130 + index + .001,
                'source_ip': '2001:db8::21' if index % 2 else '192.0.2.20', 'source_port': 32123,
                'entry_address': '192.0.2.1', 'entry_port': 15453, 'component': 'mosdns',
                'transport': 'tcp' if index % 2 else 'udp', 'domain': f'{index}.synthetic-query.example.test.',
                'record_type': 'AAAA' if index % 2 else 'A', 'qtype': 28 if index % 2 else 1, 'qclass': 1,
                'same_key_packets': 1, 'rcode': 'NOERROR' if index % 3 else 'NXDOMAIN', 'rcode_value': 0 if index % 3 else 3,
                'answer_count': 1 if index % 3 else 0,
                'addresses': (['2001:db8::8'] if index % 2 else ['192.0.2.8']) if index % 3 else [],
                'addresses_complete': True, 'truncated': False, 'elapsed_ms': 1.25,
                'outcome': 'response_observed', 'timing_scope': 'passive_entry_packet_interval', 'branch': None, 'cache_hit': None})
        rows[129].update(timing_scope='mosdns_entry_processing', resolution={'route': 'mosdns_cache'})
        rows[123].update(outcome='no_response_observed', response_at=None, elapsed_ms=None, rcode=None,
                         rcode_value=None, answer_count=None, addresses_complete=False, truncated=None)
        rows[127].update(timing_scope='mosdns_entry_processing', resolution={'route': 'unbound_forward', 'upstream_ms': 1.1})
        for index, path, basis in [(101, 'cn_fallback', 'cn_fallback'), (103, 'unbound_raw', 'cn_local'),
                                   (105, 'custom_forward', 'force_forward_list'), (107, 'custom_forward', 'auto_forward'),
                                   (109, 'forward_failed', 'non_a_aaaa')]:
            rows[index].update(timing_scope='mosdns_entry_processing',
                               resolution={'route': path, 'trigger': basis, 'upstream_ms': 4.2})
        rows[109].update(elapsed_ms=1000, response_at=rows[109]['observed_at'] + 1)
        rows[111].update(elapsed_ms=201, response_at=rows[111]['observed_at'] + .201,
                         resolution={'route': 'unbound_raw', 'trigger': 'non_a_aaaa', 'upstream_ms': 120})
        rows[113].update(resolution={'route': 'local_hosts'})
        rows[115].update(resolution={'route': 'local_policy'}, answer_count=0, addresses=[],
                         timing_scope='mosdns_entry_processing', elapsed_ms=.076,
                         response_at=rows[115]['observed_at'] + .000076)
        # An upstream REFUSED with an explicit pass is evaluated but not blocked.
        rows[126].update(rcode='REFUSED', rcode_value=5, answer_count=0, addresses=[],
                         timing_scope='mosdns_entry_processing', filter={'action': 'pass', 'revision': filter_revision})
        for index in range(4, 129, 4):
            rows[index].update(rcode='REFUSED', rcode_value=5, answer_count=0, addresses=[], timing_scope='mosdns_entry_processing',
                               filter={'action': 'block', 'revision': filter_revision, 'id': 'a' * 24,
                                       'source': '合成订阅', 'rule': f'||{index}.synthetic-query.example.test^'})
        # The same domain appears on both sides of the blocked-list page boundary.
        rows[28]['domain'] = rows[32]['domain']
        rows[28]['filter'] = rows[32]['filter']
        rows[124]['domain'] = f'124.{"a" * 60}.{"b" * 60}.{"c" * 60}.example.test.'
        rows[124]['filter']['rule'] = '||' + rows[124]['domain'].removesuffix('.') + '^'
        recorder.store.append(rows[:128]); recorder.store.append(rows[128:])
        now = int(time.time())
        recorder.store.record_coverage(now - 600, now)
    if recorder.enabled:
        recorder.updated_at = time.time()
    value = recorder.request(payload)
    if payload['operation'] == 'configure':
        recorder.phase = 'recording' if recorder.enabled else 'disabled'
        value = recorder.status()
    if controls['malformed'] and payload['operation'] == 'recent':
        value['events'] = [{'id': 'malformed synthetic response'}]
    return value


server.runtime_client.query_records_request = records
server.runtime_client.manager_request = manager


def source_catalog():
    if request.method == 'GET' and controls['catalog_failure']:
        controls['catalog_failure'] = False
        return jsonify({'error': '合成的设备目录读取失败'}), 503
    return real_catalog()


server.source_device_groups = source_catalog


@server.app.post('/fixture/query-control')
def query_control():
    body = request.get_json()
    if body.get('seed_observations'):
        recorder.observations.remember([{'source_ip': ip, 'observed_at': time.time() - 2}
                                        for ip in ('192.0.2.20', '2001:db8::21')])
        recorder.observations.collect()
    if body.get('packet_loss'):
        recorder.count('kernel_drops', 7)
        recorder.count('discarded_pending', 3)
        recorder.count('tcp_gaps', 2)
    if body.get('switch_to_core'):
        recorder.core_active = True
        recorder.count('core_event_drops', 4)
    for key in controls:
        if key in body: controls[key] = bool(body[key])
    if body.get('clear_records'):
        recorder.request({'operation': 'clear'})
    if body.get('seed_records'):
        records({'operation': 'configure', 'enabled': True})
    if body.get('seed_allow'):
        for number in range(1, 7):
            filter_state['allow'][f'allow-{number}.example.test'] = None
    if 'filter_changed' in body:
        filter_state['revision'] = 'b' * 64 if body['filter_changed'] else filter_revision
    if body.get('remove_first_source'):
        filter_state['sources'].pop(0)
    if 'filter_available' in body:
        available = bool(body['filter_available'])
        filter_state.update(available=available, mode='mosdns' if available else 'recursive')
    if 'device_rename' in body:
        with server._source_device_db(write=True) as db:
            owner = source_devices.address_owners(source_devices.catalog(db))['192.0.2.20']
            source_devices.mutate(db, source_devices.validate_action({
                'action': 'rename', 'device_id': owner, 'name': body['device_rename']}))
    return jsonify({'ok': True})


httpd = fixture['make_server']('127.0.0.1', 0, server.app, threaded=True)
print(json.dumps({'port': httpd.server_port}), flush=True)
httpd.serve_forever()
