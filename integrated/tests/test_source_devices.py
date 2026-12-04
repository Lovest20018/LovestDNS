from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import ipaddress
import json
from pathlib import Path
import runpy
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import time
from threading import Barrier

import pytest
import server
from runtime import source_neighbors
from runtime.query_recorder import Recorder
from runtime.source_devices import DATABASE, export_legacy_database, migrate, read_catalog
from test_browser_auth import provision
from test_integrated_api import AUTH, client
from test_query_records import event


LEGACY = '/api/v1/source-devices'
GROUPS = LEGACY + '/groups'
PENDING = LEGACY + '/pending'
MAC_SETTINGS = LEGACY + '/mac'
MAC_EVIDENCE = MAC_SETTINGS + '/evidence'
RECORDS = '/api/v1/query-records'


def data(response):
    assert response.status_code == 200, response.get_json()
    return response.get_json()['data']


def create(ip, name, *, duplicate=False):
    return {'action': 'create', 'ip': ip, 'name': name, 'previous_device_id': None, 'allow_duplicate': duplicate}


def bind(ip, destination, previous=None):
    return {'action': 'bind', 'ip': ip, 'device_id': destination, 'previous_device_id': previous}


def test_old_addresses_migrate_once_and_collisions_remain_reviewable(client):
    api, _, state = client
    rows = [('192.0.2.8', 'Native'), ('::ffff:c000:208', 'Mapped duplicate'),
            ('2001:db8::8', 'Native'), ('::ffff:c000:209', 'Mapped only')]
    with closing(sqlite3.connect(state / DATABASE)) as db, db:
        db.execute('CREATE TABLE devices (ip TEXT PRIMARY KEY, name TEXT NOT NULL)')
        db.executemany('INSERT INTO devices VALUES (?,?)', rows)
    first = data(api.get(GROUPS, headers=AUTH))
    groups = first['groups']
    assert len(groups) == 4 and len({item['device_id'] for item in groups}) == 4
    ipv4 = next(item for item in groups if item['addresses'] == ['192.0.2.8'])
    duplicate = next(item for item in groups if item['legacy_ip'] == '::ffff:c000:208')
    assert duplicate['name'] == 'Mapped duplicate' and duplicate['addresses'] == []
    assert [group['addresses'] for group in groups if group['name'] == 'Mapped only'] == [['192.0.2.9']]
    assert sorted(group['addresses'] for group in groups if group['name'] == 'Native') == [['192.0.2.8'], ['2001:db8::8']]
    server._source_device_inodes.clear()  # A fresh worker repeats the schema check.
    assert data(api.get(GROUPS, headers=AUTH)) == first
    assert data(api.get(LEGACY, headers=AUTH))['devices'] == {
        '192.0.2.8': 'Native', '2001:db8::8': 'Native', '::ffff:c000:208': 'Mapped duplicate', '192.0.2.9': 'Mapped only'}

    result = data(api.post(GROUPS, headers=AUTH, json=bind('::ffff:192.0.2.8', duplicate['device_id'], ipv4['device_id'])))
    restored = next(item for item in result['groups'] if item['device_id'] == duplicate['device_id'])
    assert restored['addresses'] == ['192.0.2.8'] and restored['legacy_ip'] is None
    assert data(api.get(LEGACY, headers=AUTH))['devices']['192.0.2.8'] == 'Mapped duplicate'


def test_legacy_write_distinguishes_exact_imported_alias_and_requires_explicit_discard(client):
    api, _, state = client
    old_v4 = '::FFFF:C000:0208'
    old_v6 = '2001:0DB8:0000::8'
    with closing(sqlite3.connect(state / DATABASE)) as db, db:
        db.execute('CREATE TABLE devices (ip TEXT PRIMARY KEY, name TEXT NOT NULL)')
        db.executemany('INSERT INTO devices VALUES (?,?)', [('192.0.2.8', 'IPv4'), (old_v4, 'Mapped'),
                       ('2001:db8::8', 'IPv6'), (old_v6, 'Expanded'), ('fe80::1%eth0', 'Scoped')])
    groups = data(api.get(GROUPS, headers=AUTH))['groups']
    assert api.put(LEGACY, headers=AUTH, json={'ip': '2001:0db8::8', 'name': ''}).status_code == 409
    assert data(api.put(LEGACY, headers=AUTH, json={'ip': old_v4, 'name': ''}))['devices'] == {
        '192.0.2.8': 'IPv4', '2001:db8::8': 'IPv6', old_v6: 'Expanded', 'fe80::1%eth0': 'Scoped'}
    scoped = next(group for group in groups if group['name'] == 'Scoped')
    action = {'action': 'discard_legacy', 'device_id': scoped['device_id'], 'legacy_ip': 'fe80::1%eth0'}
    assert api.post(GROUPS, headers=AUTH, json=dict(action, legacy_ip='fe80::2%eth0')).status_code == 409
    data(api.post(GROUPS, headers=AUTH, json=action))
    assert 'fe80::1%eth0' not in data(api.get(LEGACY, headers=AUTH))['devices']
    assert data(api.put(LEGACY, headers=AUTH, json={'ip': old_v6, 'name': ''}))['devices'] == {
        '192.0.2.8': 'IPv4', '2001:db8::8': 'IPv6'}


def test_v1_migration_preserves_device_ids_and_hot_journal_recovers(tmp_path):
    path = tmp_path / DATABASE
    device_id = 'a' * 32
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('PRAGMA page_size=1024')
        migrate(db)
        db.execute('DROP TABLE source_mac_interfaces')
        db.execute('DROP TABLE device_macs')
        db.execute('PRAGMA user_version=1')
        db.execute('INSERT INTO device_groups VALUES (?, ?, NULL)', (device_id, 'Original'))
        db.execute('INSERT INTO device_addresses VALUES (?, ?)', ('192.0.2.3', device_id))
        db.execute('INSERT INTO devices VALUES (?, ?)', ('192.0.2.3', 'Original'))
        db.execute('CREATE TABLE padding (data BLOB)')
        db.executemany('INSERT INTO padding VALUES (zeroblob(2000))', [()] * 30)
    with closing(sqlite3.connect(path)) as db, db:
        migrate(db)
        migrate(db)
        assert db.execute('PRAGMA user_version').fetchone() == (2,)
    updated = read_catalog(tmp_path)
    assert updated[0]['device_id'] == device_id and updated[0]['macs'] == []

    crashed_transaction = '''
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute('PRAGMA cache_size=2')
db.execute('PRAGMA synchronous=FULL')
db.execute('BEGIN IMMEDIATE')
db.execute("UPDATE device_groups SET name='Uncommitted'")
db.execute('UPDATE padding SET data=randomblob(2000)')
os._exit(0)
'''
    subprocess.run([sys.executable, '-c', crashed_transaction, str(path)], check=True, timeout=10)
    assert path.with_name(DATABASE + '-journal').stat().st_size > 512
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        try:
            db.execute('SELECT name FROM device_groups').fetchall()
        except sqlite3.OperationalError as exc:
            assert 'readonly' in str(exc)
        else:
            raise AssertionError('SQLite fixture did not leave a hot rollback journal')
    assert read_catalog(tmp_path) == updated


def test_management_permissions_duplicate_names_and_legacy_changes(client, monkeypatch):
    api, _, _ = client
    monkeypatch.setenv('SUITE_READ_TOKEN', 'source-group-observer')
    observer = {'Authorization': 'Bearer source-group-observer'}
    for path in (GROUPS, PENDING, RECORDS + '?device_id=' + 'a' * 32, RECORDS + '/summary?group=devices'):
        assert api.get(path).status_code == 401
        assert api.get(path, headers=observer).status_code == 403
    assert api.post(GROUPS, headers=observer, json=create('192.0.2.8', 'Phone')).status_code == 403
    csrf = {'X-CSRF-Token': provision(client)}
    assert api.post(GROUPS, json=create('192.0.2.8', 'Phone')).status_code == 403
    first = data(api.post(GROUPS, headers=csrf, json=create('192.0.2.8', 'Phone')))['groups'][0]
    assert api.post(GROUPS, headers=csrf, json=create('2001:db8::9', 'phone')).status_code == 409
    groups = data(api.post(GROUPS, headers=csrf, json=create('2001:db8::9', 'Phone', duplicate=True)))['groups']
    second = next(group for group in groups if group['device_id'] != first['device_id'])
    assert len(groups) == 2 and second['name'] == first['name']
    assert api.post(GROUPS, headers=csrf, json=bind('2001:db8::9', first['device_id'])).status_code == 409
    moved = data(api.post(GROUPS, headers=csrf, json=bind('2001:db8::9', first['device_id'], second['device_id'])))['groups']
    assert len(moved) == 1 and moved[0]['addresses'] == ['192.0.2.8', '2001:db8::9']
    assert api.post(GROUPS, headers=csrf, json={'action': 'delete', 'device_id': first['device_id'],
                                               'binding_revision': first['binding_revision']}).status_code == 409
    assert api.put(LEGACY, headers=csrf, json={'ip': '192.0.2.8', 'name': 'Different'}).status_code == 409
    assert data(api.put(LEGACY, headers=csrf, json={'ip': '192.0.2.8', 'name': 'Phone'}))['devices'] == {
        '192.0.2.8': 'Phone', '2001:db8::9': 'Phone'}
    assert data(api.put(LEGACY, headers=csrf, json={'ip': '::ffff:192.0.2.8', 'name': ''}))['devices'] == {'2001:db8::9': 'Phone'}
    renamed = data(api.post(GROUPS, headers=csrf, json={'action': 'rename', 'device_id': first['device_id'],
                                                      'name': 'Travel phone'}))['groups'][0]
    assert data(api.get(LEGACY, headers=csrf))['devices'] == {'2001:db8::9': 'Travel phone'}
    assert data(api.post(GROUPS, headers=csrf, json={'action': 'delete', 'device_id': first['device_id'],
                                                   'binding_revision': renamed['binding_revision']}))['groups'] == []


def test_simultaneous_address_claim_only_has_one_winner(client):
    api, _, state = client
    data(api.post(GROUPS, headers=AUTH, json=create('192.0.2.2', 'First')))
    devices = data(api.post(GROUPS, headers=AUTH, json=create('192.0.2.3', 'Second')))['groups']
    gate = Barrier(2, timeout=5)

    def claim(device):
        with server.app.test_client() as worker:
            gate.wait()
            return worker.post(GROUPS, headers=AUTH, json=bind('2001:db8::1', device['device_id'])).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(claim, devices)) == [200, 409]
    assert sum('2001:db8::1' in group['addresses'] for group in read_catalog(state)) == 1


def test_mac_suggestions_require_recent_queries_trust_and_explicit_confirmation(client, monkeypatch):
    api, _, state = client
    recorder = Recorder(state, state)
    mac = '02:00:00:00:00:08'
    scope = 'lan0@020000000001'
    v4, v6, old = '192.0.2.8', 'fd00:1234::8', '192.0.2.9'
    sample_calls = []
    evidence_state = {'confirmable': True, 'mac': mac}
    monkeypatch.setattr(server.runtime_client, 'query_records_request', recorder.request)
    monkeypatch.setattr(source_neighbors, 'supported', lambda: True)
    monkeypatch.setattr(source_neighbors, 'interface_networks', lambda: {'lan0': ['192.0.2.0/24']})

    class Neighbors:
        sampled = 0

        def lookup(self, ip, _last_query):
            assert ip in (v4, v6), 'a source without a recent query was looked up'
            return 'observed', {'scope': scope, 'interface': 'lan0', 'state': 'reachable', 'confirmed_age': 1,
                                'local_admin': True, **evidence_state}

    def sample(interfaces):
        sample_calls.append(tuple(interfaces))
        return Neighbors()

    monkeypatch.setattr(source_neighbors, 'sample', sample)
    monkeypatch.setenv('SUITE_READ_TOKEN', 'mac-observer')
    observer = {'Authorization': 'Bearer mac-observer'}

    def evidence(ip):
        return data(api.get(MAC_EVIDENCE, headers=AUTH, query_string={'ip': ip}))

    def action(action_name, device_id, **fields):
        return api.post(GROUPS, headers=AUTH, json={'action': action_name, 'device_id': device_id, **fields})

    def pending():
        return {item['ip']: item for item in data(api.get(PENDING, headers=AUTH))['items']}

    try:
        now = time.time()
        recorder.store.append([dict(event(i), source_ip=ip, observed_at=now - age)
                               for i, (ip, age) in enumerate(((v4, 5), (v6, 5), (old, 150)), start=1)])
        for path in (MAC_SETTINGS, MAC_EVIDENCE + '?ip=' + v4):
            assert api.get(path, headers=observer).status_code == 403
        first = data(api.get(MAC_SETTINGS, headers=AUTH))
        assert first['interfaces'] == [] and first['links'] == ['lan0'] and first['available']
        assert first['link_networks'] == {'lan0': ['192.0.2.0/24']}
        assert evidence(v4)['status'] == 'recording_off'
        recorder.configure(True)
        assert evidence(v4)['status'] == 'no_interfaces'
        assert sample_calls == []
        selected = {'interfaces': ['lan0'], 'revision': first['revision']}
        assert api.put(MAC_SETTINGS, headers=observer, json=selected).status_code == 403
        assert api.put(MAC_SETTINGS, headers=AUTH, json=dict(selected, interfaces=['lan1'])).status_code == 409
        settings = data(api.put(MAC_SETTINGS, headers=AUTH, json=selected))
        assert api.put(MAC_SETTINGS, headers=AUTH, json=selected).status_code == 409
        assert evidence(old)['status'] == 'no_recent_query'
        assert evidence('fe80::8')['status'] == 'no_evidence'
        assert 'mac_hint' not in pending()[v6] and sample_calls == []

        group = data(api.post(GROUPS, headers=AUTH, json=create(v4, 'Phone')))['groups'][0]
        phone = group['device_id']
        assert evidence(v4)['evidence']['mac'] == mac
        confirmation = {'ip': v4, 'scope': scope, 'mac': mac}
        evidence_state['confirmable'] = False
        assert action('confirm_mac', phone, **confirmation).status_code == 409
        assert data(api.get(GROUPS, headers=AUTH))['groups'][0]['macs'] == []
        evidence_state['confirmable'] = True

        query = server.runtime_client.query_records_request
        sampled = []

        def sample_without_write_lock(payload):
            if payload['operation'] == 'mac_evidence':
                with closing(sqlite3.connect(state / DATABASE, timeout=.1)) as db, db:
                    db.execute('BEGIN IMMEDIATE')
                    sampled.append(payload['ip'])
            return query(payload)

        with monkeypatch.context() as patch:
            patch.setattr(server.runtime_client, 'query_records_request', sample_without_write_lock)
            confirmed = data(action('confirm_mac', phone, **confirmation))['groups'][0]
        assert sampled == [v4]
        assert confirmed['binding_revision'] == group['binding_revision']
        assert confirmed['mac_revision'] != group['mac_revision']
        assert action('delete', phone, binding_revision=group['binding_revision'],
                      mac_revision=group['mac_revision']).status_code == 409
        hint = pending()[v6]['mac_hint']
        assert hint['device_id'] == phone and hint['mac'] == mac and hint['scope'] == scope
        assert 'mac_hint' not in pending()[old]
        assert read_catalog(state)[0]['addresses'] == [v4]

        accept = dict(confirmation, ip=v6)
        evidence_state['mac'] = '02:00:00:00:00:09'
        assert action('accept_mac', phone, **accept).status_code == 409
        evidence_state['mac'] = mac
        devices = data(api.post(GROUPS, headers=AUTH, json=create(v6, 'Another device')))['groups']
        other = next(item['device_id'] for item in devices if item['device_id'] != phone)
        assert action('confirm_mac', other, **accept).status_code == 409
        assert action('accept_mac', phone, **accept).status_code == 409
        data(action('unbind', other, ip=v6))
        data(action('unbind', phone, ip=v4))
        assert read_catalog(state)[0]['device_id'] == phone and read_catalog(state)[0]['addresses'] == []
        assert data(action('accept_mac', phone, **accept))['groups'][0]['addresses'] == [v6]
        data(api.put(MAC_SETTINGS, headers=AUTH, json={'interfaces': [], 'revision': settings['revision']}))
        assert evidence(v6)['status'] == 'no_interfaces'
        assert action('accept_mac', phone, **confirmation).status_code == 409
        data(action('unbind', phone, ip=v6))
        assert data(action('forget_mac', phone, scope=scope, mac=mac))['groups'] == []
    finally:
        recorder.store.close()


def test_previous_lease_queries_cannot_confirm_a_new_mac(client, monkeypatch):
    api, _, state = client
    recorder = Recorder(state, state)
    now = time.time()
    link = source_neighbors.LanLink(2, 'lan0', bytes.fromhex('020000000001'))
    mac = bytes.fromhex('020000000008')
    ipv4, ipv6 = '192.0.2.8', 'fd00:1234::8'
    addresses = [(2, ipaddress.ip_address('192.0.2.1'), 24), (2, ipaddress.ip_address('fd00:1234::1'), 64)]
    routes = [source_neighbors.Route(ipaddress.ip_network((ip, prefix), strict=False), 2, True)
              for _, ip, prefix in addresses]
    updates = {ipv4: now - 25, ipv6: now - 10}

    def sample(_interfaces):
        rows = [source_neighbors.Neighbor(2, ipaddress.ip_address(ip), mac, source_neighbors.REACHABLE, False, 1, updated)
                for ip, updated in updates.items()]
        return source_neighbors.Inventory({2: link}, addresses, routes, (), rows)

    monkeypatch.setattr(server.runtime_client, 'query_records_request', recorder.request)
    monkeypatch.setattr(source_neighbors, 'supported', lambda: True)
    monkeypatch.setattr(source_neighbors, 'interface_networks', lambda: {'lan0': []})
    monkeypatch.setattr(source_neighbors, 'sample', sample)
    try:
        config = data(api.get(MAC_SETTINGS, headers=AUTH))
        data(api.put(MAC_SETTINGS, headers=AUTH, json={'interfaces': ['lan0'], 'revision': config['revision']}))
        recorder.configure(True)
        recorder.store.append([dict(event(1), source_ip=ipv4, observed_at=now - 20),
                               dict(event(2), source_ip=ipv6, observed_at=now - 20)])
        group = data(api.post(GROUPS, headers=AUTH, json=create(ipv4, 'Phone')))['groups'][0]
        confirmation = {'device_id': group['device_id'], 'scope': link.scope, 'mac': mac.hex(':')}
        data(api.post(GROUPS, headers=AUTH, json=dict(confirmation, action='confirm_mac', ip=ipv4)))

        def pending():
            return next(item for item in data(api.get(PENDING, headers=AUTH))['items'] if item['ip'] == ipv6)

        evidence = data(api.get(MAC_EVIDENCE, headers=AUTH, query_string={'ip': ipv6}))
        assert evidence['status'] == 'query_before_neighbor' and evidence['evidence'] is None
        assert 'mac_hint' not in pending()
        accept = dict(confirmation, action='accept_mac', ip=ipv6)
        assert api.post(GROUPS, headers=AUTH, json=accept).status_code == 409
        assert read_catalog(state)[0]['addresses'] == [ipv4]
        recorder.store.append([dict(event(3), source_ip=ipv6, observed_at=now - 3)])
        assert pending()['mac_hint']['device_id'] == group['device_id']
        assert data(api.post(GROUPS, headers=AUTH, json=accept))['groups'][0]['addresses'] == [ipv4, ipv6]
    finally:
        recorder.store.close()


def test_neighbor_inventory_limits_mac_evidence_to_unambiguous_direct_sources():
    address, network = ipaddress.ip_address, ipaddress.ip_network
    link = source_neighbors.LanLink(2, 'lan0', bytes.fromhex('020000000001'))
    other = source_neighbors.LanLink(3, 'lan1', bytes.fromhex('020000000002'))
    active = source_neighbors.REACHABLE
    static = source_neighbors.PERMANENT
    mac = bytes.fromhex('020000000008')
    query_at = time.time()
    routes = [source_neighbors.Route(network('192.0.2.0/24'), 2, True),
              source_neighbors.Route(network('fd00:1234::/64'), 2, True),
              source_neighbors.Route(network('192.0.2.66/32'), 2, False)]
    local = [(2, address('192.0.2.2'), 24), (2, address('fd00:1234::2'), 64)]

    def neighbor(ip, *, netif=2, supplied_mac=mac, state=active, age=2, router=False):
        return source_neighbors.Neighbor(netif, address(ip), supplied_mac, state, router, age, query_at - 5)

    def inventory(*rows, gateways=(), links=None, addresses=local, direct_routes=routes):
        return source_neighbors.Inventory(links or {2: link, 3: other}, addresses, direct_routes, set(gateways), rows)

    v4, v6 = neighbor('192.0.2.8'), neighbor('fd00:1234::8')
    normal = inventory(v4, v6)
    status, found_v4 = normal.lookup(str(v4.ip), query_at)
    _, found_v6 = normal.lookup(str(v6.ip), query_at)
    assert status == 'observed' and found_v4['scope'] == found_v6['scope'] == link.scope
    assert found_v4['mac'] == found_v6['mac'] and found_v6['confirmable']
    for row in (neighbor('fe80::8'), neighbor('fd00:5678::8'), neighbor('192.0.2.2'), neighbor('192.0.2.66')):
        assert inventory(row).lookup(str(row.ip), query_at) == ('no_evidence', None)
    for row in (neighbor(str(v6.ip), age=61), neighbor(str(v6.ip), state=static),
                neighbor(str(v6.ip), state=0x04), neighbor(str(v6.ip), age=None)):
        assert inventory(row).lookup(str(row.ip), query_at)[1]['confirmable'] is False
    duplicated = inventory(v4, neighbor(str(v4.ip), netif=3), links={2: link})
    assert duplicated.lookup(str(v4.ip), query_at) == ('ambiguous_interface', None)
    overlapping = inventory(v4, links={2: link}, addresses=[*local, (3, address('192.0.2.254'), 23)])
    assert overlapping.lookup(str(v4.ip), query_at) == ('ambiguous_interface', None)
    assert inventory(v4, v6, gateways=[(2, v4.ip)]).lookup(str(v6.ip), query_at) == ('shared_or_gateway', None)
    assert inventory(v4, neighbor(str(v6.ip), state=0x40, router=True)).lookup(str(v4.ip), query_at) == ('shared_or_gateway', None)
    assert inventory(v4, neighbor('192.0.2.9')).lookup(str(v4.ip), query_at) == ('shared_or_gateway', None)
    assert inventory(v4, neighbor('192.0.2.9', supplied_mac=other.mac)).lookup(str(v4.ip), query_at)[1]['confirmable']
    second_lan = neighbor('198.51.100.8', netif=3)
    separate = inventory(v4, second_lan, addresses=[*local, (3, address('198.51.100.1'), 24)],
                         direct_routes=[*routes, source_neighbors.Route(network('198.51.100.0/24'), 3, True)])
    assert separate.lookup(str(v4.ip), query_at)[1]['scope'] == link.scope
    assert separate.lookup(str(second_lan.ip), query_at)[1]['scope'] == other.scope


def test_route_inventory_excludes_gateways_in_multipath_and_cross_family_routes(monkeypatch):
    from runtime import rtnetlink
    address = ipaddress.ip_address

    def attribute(key, value):
        length = rtnetlink.ATTR.size + len(value)
        return rtnetlink.ATTR.pack(length, key) + value + bytes(-length % 4)

    def nexthop(index, tag, value):
        attributes = attribute(tag, value)
        return source_neighbors.NEXTHOP.pack(source_neighbors.NEXTHOP.size + len(attributes), 0, 0, index) + attributes

    default = source_neighbors.ROUTE.pack(socket.AF_INET, 0, 0, 0, 254, 0, 0, 1, 0)
    via = struct.pack('=H', socket.AF_INET6) + address('fe80::1').packed
    multipath = nexthop(2, source_neighbors.RTA_GATEWAY, address('192.0.2.1').packed)
    multipath += nexthop(3, source_neighbors.RTA_VIA, via)
    messages = [default + attribute(source_neighbors.RTA_MULTIPATH, multipath),
                default + attribute(source_neighbors.RTA_OIF, struct.pack('=I', 4))
                + attribute(source_neighbors.RTA_VIA, via)]
    monkeypatch.setattr(rtnetlink, 'dump', lambda *_: iter(messages))
    assert source_neighbors.route_inventory() == ([], {(2, address('192.0.2.1')), (3, address('fe80::1')), (4, address('fe80::1'))})
    messages[:] = [default + attribute(source_neighbors.RTA_NH_ID, struct.pack('=I', 42))]
    with pytest.raises(ValueError, match='unresolved_route_nexthop'):
        source_neighbors.route_inventory()


def test_pending_sources_and_analytics_have_independent_read_slots(tmp_path):
    recorder = Recorder(tmp_path, tmp_path)
    try:
        with recorder.summary_slot:
            assert recorder.request({'operation': 'observed_sources', 'hours': 24})['items'] == []
        with recorder.pending_slot:
            assert recorder.request({'operation': 'analytics', 'hours': 24})['total'] == 0
    finally:
        recorder.store.close()


def test_dns_observations_group_full_rank_and_keep_paging_boundaries(client, monkeypatch):
    api, _, state = client
    recorder = Recorder(state, state)
    monkeypatch.setattr(server.runtime_client, 'query_records_request', recorder.request)
    try:
        end = int(time.time())
        v4, v6, mapped = '192.0.2.8', '2001:db8::8', '::FFFF:192.0.2.8'
        router, temporary = '192.0.2.1', '2001:db8::1234'
        device = data(api.post(GROUPS, headers=AUTH, json=create(v4, 'Phone')))['groups'][0]['device_id']
        data(api.post(GROUPS, headers=AUTH, json=bind(v6, device)))
        base = event()
        rows = []
        for address, count, blocked in [(v4, 3, 1), (v6, 3, 1), (mapped, 1, 1), (router, 4, 2), (temporary, 1, 0),
                                        *((f'198.51.100.{i}', 4, 2) for i in range(1, 13))]:
            for sample in range(count):
                sequence = len(rows)
                rows.append({**base, 'id': f'record:{sequence}', 'observed_at': end - 200 + sequence,
                             'source_ip': address, 'domain': f'{sequence}.example.test.',
                             'filter': {'action': 'block' if sample < blocked else 'pass'}})
        recorder.store.append(rows)
        recorder.store.record_coverage(end - 3600, end)
        plain = data(api.get(RECORDS + '/summary?hours=1', headers=AUTH))
        summary = data(api.get(RECORDS + '/summary?hours=1&group=devices', headers=AUTH))
        assert plain['total'] == summary['total'] == len(rows)
        assert plain['blocked'] == summary['blocked']
        assert plain['source_count'] == summary['source_count'] == 17
        assert not {v4, v6} & {item['value'] for item in plain['sources']}
        ranked = summary['device_sources'][0]
        assert ranked['device_id'] == device and ranked['count'] == 7
        assert summary['blocked_device_sources'][0]['count'] == 3
        assert summary['blocked_device_sources'][0]['device_id'] == device
        filters = {'device_id': device, 'device_revision': ranked['binding_revision'], 'limit': 2,
                   'start': summary['start'], 'end': summary['end'], 'snapshot': summary['snapshot']}
        page = data(api.get(RECORDS, query_string=filters, headers=AUTH))
        assert page['device_revision'] == ranked['binding_revision']
        observed = list(page['events'])
        while page['next_before']:
            page = data(api.get(RECORDS, query_string={**filters, 'before': page['next_before']}, headers=AUTH))
            observed.extend(page['events'])
        assert len({row['id'] for row in observed}) == len(observed) == 7
        assert {row['source_ip'] for row in observed} == {v4, v6, mapped}
        blocked = data(api.get(RECORDS, query_string={**filters, 'decision': 'block', 'limit': 50}, headers=AUTH))
        assert len(blocked['events']) == 3
        assert len(data(api.get(RECORDS, query_string={'source': v4}, headers=AUTH))['events']) == 4
        assert api.get(RECORDS, query_string={'device_id': device, 'before': 2}, headers=AUTH).status_code == 400

        pending = data(api.get(PENDING, query_string={'hours': 24, 'search': '192.0.2.'}, headers=AUTH))
        assert pending['items'] == [{'ip': router, 'count': 4, 'last_seen': end - 190}]
        assert pending['coverage'] == 'partial' and pending['status']['enabled'] is False
        pending = data(api.get(PENDING, query_string={'limit': 1}, headers=AUTH))
        next_query = {key: pending[key] for key in ('end', 'snapshot', 'catalog_revision')}
        next_query.update(limit=1, offset=pending['next_offset'])
        another = data(api.get(PENDING, query_string=next_query, headers=AUTH))
        assert another['items'][0]['ip'] != pending['items'][0]['ip']
        assert data(api.get(PENDING, query_string={'search': 'DB8'}, headers=AUTH))['items'][0]['ip'] == temporary

        data(api.post(GROUPS, headers=AUTH, json={'action': 'unbind', 'ip': v6, 'device_id': device}))
        assert api.get(RECORDS, query_string={**filters, 'before': 4}, headers=AUTH).status_code == 409
        assert api.get(PENDING, query_string=next_query, headers=AUTH).status_code == 409
        refreshed = data(api.get(RECORDS + '/summary?hours=1&group=devices', headers=AUTH))
        assert refreshed['catalog_revision'] != summary['catalog_revision']
        assert all(item['count'] == 4 for item in refreshed['device_sources'] if item.get('device_id') == device)
        assert len(data(api.get(RECORDS, query_string={'device_id': device}, headers=AUTH))['events']) == 4
    finally:
        recorder.store.close()


def test_native_rollback_keeps_newer_remarks_available_as_an_old_database(client, monkeypatch, tmp_path):
    api, data_dir, state = client
    # The synthetic old release has the actual old source-devices table.
    with closing(sqlite3.connect(state / DATABASE)) as db, db:
        db.execute('CREATE TABLE devices (ip TEXT PRIMARY KEY, name TEXT NOT NULL)')
        db.execute('INSERT INTO devices VALUES (?,?)', ('192.0.2.8', 'Before upgrade'))
    home = tmp_path / 'install'
    old = home / 'releases' / '0.2.3'
    old.mkdir(parents=True)
    (home / 'current').mkdir()
    backup = tmp_path / 'backups' / 'test-upgrade'
    backup.mkdir(parents=True)
    for folder in (state, data_dir):
        shutil.copytree(folder, backup / folder.name)
    (backup / 'release.json').write_text(json.dumps({'release': str(old)}))
    config, unit = tmp_path / 'instance.env', tmp_path / 'instance.service'
    for live, saved in ((config, 'service.env'), (unit, 'service.unit')):
        live.write_text('new\n')
        (backup / saved).write_text('old\n')
    device = data(api.get(GROUPS, headers=AUTH))['groups'][0]
    identifier = device['device_id']
    data(api.post(GROUPS, headers=AUTH, json=bind('2001:db8::8', identifier)))
    data(api.post(GROUPS, headers=AUTH, json={'action': 'rename', 'device_id': identifier, 'name': 'After upgrade'}))

    restore = runpy.run_path(str(Path(__file__).resolve().parents[2] / 'packaging/native/install.py'))['restore']
    switched = []
    for hook, substitute in {'is_active': lambda _: True, 'stop': lambda _: None,
                              'switch': lambda path, release: switched.append(release),
                              'command': lambda *args, **kwargs: None, 'configure_online_updater': lambda *_: None,
                              'healthy': lambda _: {'ready': True}}.items():
        monkeypatch.setitem(restore.__globals__, hook, substitute)
    instance = {'home': home, 'storage': tmp_path, 'name': 'fixture', 'config': config, 'unit': unit}
    assert restore(instance, backup, manual=True) == {'ready': True}
    assert switched == [old]
    with closing(sqlite3.connect(state / DATABASE)) as db:
        assert dict(db.execute('SELECT ip,name FROM devices')) == {'192.0.2.8': 'Before upgrade'}
        assert db.execute('PRAGMA user_version').fetchone() == (0,)
    displaced = next((tmp_path / 'backups').glob('pre-rollback-*')) / 'state'
    assert read_catalog(displaced)[0]['device_id'] == identifier
    recovered = tmp_path / 'recovered-remarks.sqlite'
    assert export_legacy_database(displaced / DATABASE, recovered) == 2
    with closing(sqlite3.connect(recovered)) as db:
        assert dict(db.execute('SELECT ip,name FROM devices')) == {
            '192.0.2.8': 'After upgrade', '2001:db8::8': 'After upgrade'}
        assert db.execute('PRAGMA user_version').fetchone() == (0,)
