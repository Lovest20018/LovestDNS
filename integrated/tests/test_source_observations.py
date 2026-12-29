import socket
import struct
import time
from types import SimpleNamespace

import pytest
import server
from runtime import source_neighbors, source_observations as obs
from runtime.query_recorder import Recorder
from test_integrated_api import anonymous, client, AUTH
from test_source_devices import data, create, GROUPS, MAC_SETTINGS

URL = '/api/v1/source-devices/observations'
IP = '192.168.1.8'
ROUTER = '192.168.1.1'
CONFIG = {**obs.DEFAULT, 'enabled': True, 'server': ROUTER}
EVIDENCE = {'scope': 'lan0@020000000001', 'mac': '00:03:93:00:00:01', 'confirmable': True}


def test_opt_in_only_and_revision(client, monkeypatch):
    api, _, state = client
    monkeypatch.setattr(source_neighbors, 'supported', lambda: True)
    monkeypatch.setattr(obs, 'local_addresses', lambda: {IP})
    assert data(api.get(URL))['settings'] == obs.DEFAULT
    assert not (state / obs.DATABASE).exists()
    assert api.put(URL, json=CONFIG).status_code == 403
    for change in ({'port': False}, {'port': 0}, {'server': IP}, {'server': '::1'},
                   {'server': 'example.test'}, {'server': '192.0.2.1'}, {'enabled': 1}):
        assert api.put(URL, headers=AUTH, json={**CONFIG, **change}).status_code == 400
    assert data(api.put(URL, headers=AUTH, json=CONFIG))['settings']['revision'] == 1
    assert api.put(URL, headers=AUTH, json=CONFIG).status_code == 409


def test_requires_login(anonymous):
    assert anonymous[0].get(URL).status_code == 401


@pytest.fixture
def recorder(client, monkeypatch):
    api, _, state = client
    rec = Recorder(state, state)
    monkeypatch.setattr(server.runtime_client, 'query_records_request', rec.request)
    monkeypatch.setattr(source_neighbors, 'supported', lambda: True)
    monkeypatch.setattr(obs, 'local_addresses', lambda: {'192.168.1.2'})
    monkeypatch.setattr(source_neighbors, 'interface_networks', lambda: {'lan0': ['192.168.1.0/24']})
    monkeypatch.setattr(obs, 'reverse_lookup', lambda *_: pytest.fail('unexpected network query'))
    rec.configure(True)
    try:
        yield rec
    finally:
        rec.stop()
        rec.store.close()


def test_mac_requires_fresh_evidence_and_never_mutates_manual_notes(client, recorder, monkeypatch):
    api, _, state = client
    obj = dict(EVIDENCE)
    inventory = SimpleNamespace(lookup=lambda *_: ('observed', obj))
    monkeypatch.setattr(recorder, 'mac_inventory', lambda *_args, **_kw: inventory)
    data(api.post(GROUPS, headers=AUTH, json=create(IP, 'original')))
    baseline = data(api.get(GROUPS))
    cfg = data(api.get(MAC_SETTINGS))
    data(api.put(MAC_SETTINGS, headers=AUTH, json={'interfaces': ['lan0'], 'revision': cfg['revision']}))
    def capture(age):
        recorder.observations.remember([{'source_ip': IP, 'observed_at': time.time() - age}])
        recorder.observations.collect()
        return data(api.get(URL))['items']
    assert capture(100) == []
    data(api.put(URL, headers=AUTH, json={**CONFIG, 'server': ''}))
    obj['confirmable'] = False
    assert capture(95) == []
    obj['confirmable'] = True
    first, = capture(90)
    assert first['vendor'] == 'Apple' and not first['changed']
    obj['mac'] = '02:00:00:00:00:08'
    pending, = capture(60)
    assert pending['pending'] and not pending['changed']
    recorder.observations.collect()
    assert data(api.get(URL))['items'][0]['pending']
    changed, = capture(30)
    assert changed['changed'] and changed['local_admin'] and not changed['vendor']
    assert changed['history'][0]['mac'] == first['mac']
    assert changed['first_seen'] == first['first_seen']
    assert data(api.get(GROUPS)) == baseline
    recorder.request({'operation': 'clear'})
    recorder.observations.collect()
    assert not data(api.get(URL))['items'] and data(api.get(GROUPS)) == baseline
    assert data(api.get(URL))['settings']['enabled']


def test_late_hint_and_ptr_never_refresh_old_mac(client, recorder, monkeypatch):
    api, _, state = client
    cfg = data(api.get(MAC_SETTINGS))
    data(api.put(MAC_SETTINGS, headers=AUTH, json={'interfaces': ['lan0'], 'revision': cfg['revision']}))
    obs.configure(state, {**CONFIG, 'server': ''})
    calls = []
    inventory = SimpleNamespace(lookup=lambda *_: ('query_before_neighbor', None),
                                late_hint=lambda ip, at: {'scope': EVIDENCE['scope'], 'mac': EVIDENCE['mac'], 'at': at})
    monkeypatch.setattr(recorder, 'mac_inventory', lambda *_args, **_kw: inventory)
    def capture(age):
        recorder.observations.remember([{'source_ip': IP, 'observed_at': time.time() - age}])
        recorder.observations.collect()
        return obs.snapshot(state)['items'][0]
    first = capture(70)
    assert first['late_hint']['mac'] == EVIDENCE['mac'] and first['mac'] is None
    assert not first['confirmed_name'] and not first['history']
    assert obs.snapshot(state, time.time() + 130)['items'][0]['late_hint'] is None
    inventory.lookup = lambda *_: ('observed', EVIDENCE)
    second = capture(50)
    assert second['mac'] and second['late_hint'] is None
    obs.configure(state, {**CONFIG, 'revision': 1})
    monkeypatch.setattr(obs, 'reverse_lookup', lambda *args: (calls.append(args) or 'test.lan', 1800))
    inventory.lookup = lambda *_: ('no_evidence', None)
    last = capture(2)
    assert last['name'] == 'test.lan' and calls == [(IP, ROUTER, 53)]
    assert last['mac'] == second['mac'] and last['last_seen'] == second['last_seen']


def test_reverse_cache_and_clear_during_lookup(recorder, monkeypatch):
    obs.configure(recorder.state, CONFIG)
    calls = []
    def resolve(*args):
        calls.append(args)
        return 'tv.lan', 60
    monkeypatch.setattr(obs, 'reverse_lookup', resolve)
    worker = recorder.observations
    worker.remember([{'source_ip': ip, 'observed_at': time.time() - 1}
                     for ip in (IP, ROUTER, '192.168.1.2', '192.0.2.8')])
    worker.collect()
    worker.collect()
    assert calls == [(IP, ROUTER, 53)]
    row, = obs.snapshot(recorder.state)['items']
    assert row['name'] == 'tv.lan' and row['mac'] is None
    assert obs.snapshot(recorder.state, time.time() + 65)['items'][0]['name'] is None
    obs.configure(recorder.state, {**CONFIG, 'revision': 1, 'port': 5354})
    assert obs.snapshot(recorder.state)['items'][0]['name'] is None
    def interrupted(*args):
        recorder.request({'operation': 'clear'})
        return 'stale.lan', 1800
    monkeypatch.setattr(obs, 'reverse_lookup', interrupted)
    worker.collect()
    assert not obs.snapshot(recorder.state)['items']


def test_timeouts_back_off_and_expire(recorder, monkeypatch):
    obs.configure(recorder.state, CONFIG)
    calls = []
    def offline(*args):
        calls.append(args)
        raise TimeoutError()
    monkeypatch.setattr(obs, 'reverse_lookup', offline)
    recorder.observations.remember([{'source_ip': IP, 'observed_at': time.time() - 5}])
    recorder.observations.collect()
    recorder.observations.collect()
    assert len(calls) == 1
    assert obs.snapshot(recorder.state, time.time() + obs.RETENTION)['items'] == []


def test_bounded_history_and_candidate_reversal():
    first = obs.observe(None, 1, EVIDENCE)
    transient = obs.observe(first, 2, {**EVIDENCE, 'mac': '02:00:00:00:00:08'})
    item = obs.observe(transient, 3, EVIDENCE)
    assert not item['candidate'] and not item['history']
    for i in range(12):
        ev = {**EVIDENCE, 'mac': f'02:00:00:00:00:{i:02x}'}
        item = obs.observe(obs.observe(item, 5 + i * 2, ev), 6 + i * 2, ev)
    assert len(item['history']) == 10
    assert not obs.observe(item, 99, {**EVIDENCE, 'scope': 'other@020000000001'})['history']


@pytest.mark.parametrize('ip,server', [(IP, ROUTER), ('fd00::8', 'fd00::1')])
def test_direct_non_recursive_ptr_wire(monkeypatch, ip, server):
    class FakeSocket:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def connect(self, address): assert address == (server, 53)
        def settimeout(self, timeout): assert timeout == 1
        def send(self, packet):
            assert packet[2:4] == b'\0\0' and packet.endswith(b'\0\x0c\0\x01')
            self.packet = packet
        def recv(self, size):
            name = b'\x02tv\x03lan\0'
            return (self.packet[:2] + struct.pack('!5H', 0x8400, 1, 1, 0, 0) + self.packet[12:]
                    + b'\xc0\x0c' + struct.pack('!HHIH', 12, 1, 9000, len(name)) + name)
    monkeypatch.setattr(socket, 'socket', lambda *_: FakeSocket())
    assert obs.reverse_lookup(ip, server, 53) == ('tv.lan', 1800)
