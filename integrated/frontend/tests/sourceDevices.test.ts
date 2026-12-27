import assert from 'node:assert/strict';
import test from 'node:test';
import { apiResponse, recording, stubImports } from './support.ts';

stubImports(new URL('../src/sourceDevices.ts', import.meta.url), {
  react: 'export const useCallback = fn => fn, useEffect = () => {}, useSyncExternalStore = (_, read) => read();',
  './suiteContext': 'export const useSuiteConfig = () => ({ caps: { instance_id: "instance" } });',
});
const devices = await import('../src/sourceDevices.ts');
const revision = 'a'.repeat(64);
const deviceId = 'c'.repeat(32);
const group = {
  device_id: deviceId, name: 'Test device', addresses: ['192.0.2.9'], binding_revision: revision,
  legacy_ip: null, macs: [], mac_revision: revision,
};

test('normalizes IPv4, IPv6 and IPv4-mapped source identities', () => {
  for (const [address, expected] of [
    [' 192.0.2.9 ', '192.0.2.9'], ['2001:0DB8:0000:0:0:0:0:0001', '2001:db8::1'],
    ['::FFFF:192.0.2.9', '192.0.2.9'], ['0:0:0:0:0:ffff:c000:0209', '192.0.2.9'],
    ['fe80::1%lan0', 'fe80::1%lan0'], ['not an address', 'not an address'],
  ]) assert.equal(devices.sourceAddressKey(address), expected);
});

test('validates pending sources, MAC settings and MAC evidence for the active instance', async t => {
  const signal = new AbortController().signal;
  const evidence = { scope: 'lan0@aaaaaaaaaaaa', interface: 'lan0', mac: '02:00:00:00:00:09',
    state: 'reachable', confirmed_age: 1, last_query: 100, local_admin: true, confirmable: true };
  const pending = { instance_id: 'instance', status: recording, start: 1, end: 361, snapshot: 8,
    catalog_revision: revision, total: 1, coverage: 'partial', history_changed: false, next_offset: null,
    items: [{ ip: group.addresses[0], count: 1, last_seen: 99, mac_hint: { ...evidence, device_id: deviceId, name: group.name } }] };
  const settings = { instance_id: 'instance', available: true, revision, links: ['lan0'], interfaces: ['lan0'],
    link_networks: { lan0: ['192.0.2.0/24'] } };
  const lookup = { instance_id: 'instance', status: 'observed', evidence };
  let payload: unknown;
  t.mock.method(globalThis, 'fetch', async () => apiResponse(payload));
  payload = pending;
  assert.deepEqual(await devices.pendingSources('instance', new URLSearchParams('hours=1'), signal), pending);
  payload = { ...pending, items: [{ ...pending.items[0], count: -1 }] };
  await assert.rejects(devices.pendingSources('instance', new URLSearchParams(), signal), /待备注来源响应无效/);
  payload = settings;
  assert.deepEqual(await devices.sourceMacSettings('instance'), settings);
  payload = { ...settings, link_networks: { lan1: ['192.0.2.0/24'] } };
  await assert.rejects(devices.sourceMacSettings('instance'), /MAC 建议设置响应无效/);
  payload = lookup;
  assert.deepEqual(await devices.lookupSourceMac('instance', group.addresses[0], signal), lookup);
  await assert.rejects(devices.lookupSourceMac('older-instance', group.addresses[0], signal), /MAC 观测响应无效/);
  payload = { ...lookup, status: 'no_evidence' };
  await assert.rejects(devices.lookupSourceMac('instance', group.addresses[0], signal), /MAC 观测响应无效/);
});

test('serializes writes and retains the last valid snapshot after a rejected payload', async t => {
  t.after(devices.clearSourceDevices);
  const bodies: unknown[] = [];
  let releaseFirst: (response: Response) => void;
  const firstResponse = new Promise<Response>(resolve => { releaseFirst = resolve; });
  t.mock.method(globalThis, 'fetch', async (path: string, init: RequestInit) => {
    assert.equal(path, '/api/v1/source-devices/groups');
    assert.equal(init.method, 'POST');
    const change = JSON.parse(String(init.body));
    bodies.push(change);
    if (bodies.length === 1) return firstResponse;
    return apiResponse({ instance_id: 'instance', groups: [{ ...group, name: change.name }], catalog_revision: revision });
  });
  const { change } = devices.useSourceDevices();
  const first = { action: 'rename', device_id: deviceId, name: 'First' } as const;
  const second = { ...first, name: 'Second' };
  const rejected = assert.rejects(change(first), /来源设备响应无效/);
  const queued = change(second);
  await Promise.resolve();
  assert.deepEqual(bodies, [first]);
  assert.equal(devices.useSourceDevices().loaded, false);
  releaseFirst!(apiResponse({ instance_id: 'old', groups: [group], catalog_revision: revision }));
  await rejected;
  await queued;
  assert.deepEqual(bodies, [first, second]);
  const result = devices.useSourceDevices();
  assert.equal(result.catalogRevision, revision);
  assert.equal(result.owners['192.0.2.9'].name, 'Second');
});

test('automatic hints never replace manual labels or assign a new MAC to historical queries', async t => {
  const item = { ip: group.addresses[0], scope: null, mac: null, local_admin: false, vendor: null, name: 'tv.lan',
    confirmed_name: null, first_seen: 10, last_seen: 50, pending: false, changed: false, history: [] };
  const payload = { instance_id: 'instance', settings: { enabled: true, server: '', port: 53, revision: 1 }, items: [item] };
  t.mock.method(globalThis, 'fetch', async () => apiResponse(payload));
  assert.deepEqual(await devices.readObservations('instance'), payload);
  await assert.rejects(devices.readObservations('other'), /实例已变化/);
  assert.equal(devices.observationLabel(item, 'TV', 22), 'TV');
  assert.equal(devices.observationLabel(item, undefined, 22), '观测 · tv.lan');
  assert.equal(devices.observationLabel(item, undefined, 5), undefined);
  const changed = { ...item, changed: true, history: [{ mac: '02:00:00:00:00:01', at: 30 }] };
  assert.match(devices.observationLabel(changed, 'TV', 22)!, /历史地址/);
  assert.match(devices.observationLabel(changed, 'TV', 40)!, /MAC 已变更/);
});
