import assert from 'node:assert/strict';
import test from 'node:test';
import type { MaintenanceRequest } from '../src/maintenanceRequests.ts';

const key = 'lovestdns-pending-maintenance';
const instance = 'instance-a';
const request: MaintenanceRequest = { action: 'apply_custom_mod', request_id: 'a'.repeat(32),
  expected_sha256: 'b'.repeat(64), created: 1700, retryRejected: true };
let reload = 0;

function useStorage(t: { after: (callback: () => void) => void }, storage: object) {
  const original = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  Object.defineProperty(globalThis, 'sessionStorage', { configurable: true, value: storage });
  t.after(() => {
    if (original) Object.defineProperty(globalThis, 'sessionStorage', original);
    else Reflect.deleteProperty(globalThis, 'sessionStorage');
  });
}

async function loadRequests(): Promise<typeof import('../src/maintenanceRequests.ts')> {
  return import('../src/maintenanceRequests.ts?test=' + ++reload);
}

test('recovers a pending request after reload only for its original instance', async t => {
  const storage = new Map<string, string>();
  useStorage(t, { getItem: storage.get.bind(storage), setItem: storage.set.bind(storage), removeItem: storage.delete.bind(storage) });
  const initial = await loadRequests();
  initial.rememberMaintenanceRequest(instance, request);
  assert.deepEqual(JSON.parse(storage.get(key)!), { instance, request });
  const recovered = await loadRequests();
  assert.deepEqual(recovered.pendingMaintenanceRequest(instance), request);
  assert.equal(recovered.pendingMaintenanceRequest('instance-b'), null);
  recovered.clearMaintenanceRequests();
  assert.equal(storage.has(key), false);
  assert.equal((await loadRequests()).pendingMaintenanceRequest(instance), null);
});

test('ignores malformed session entries and incompatible action data', async t => {
  let value = '';
  useStorage(t, { getItem: () => value });
  for (const invalid of [
    null, {}, { instance: '', request }, { instance, request: { ...request, request_id: 'short' } },
    { instance, request: { ...request, action: 'unsupported' } }, { instance, request: { ...request, created: -1 } },
    { instance, request: { ...request, expected_sha256: null } },
    { instance, request: { ...request, action: 'restart_dns_core' } },
    { instance, request: { ...request, retryRejected: 'true' } },
  ]) {
    value = JSON.stringify(invalid);
    assert.equal((await loadRequests()).pendingMaintenanceRequest(instance), null);
  }
  value = '{broken JSON';
  assert.equal((await loadRequests()).pendingMaintenanceRequest(instance), null);
});

test('uses memory when session storage is unavailable and creates fresh IDs', async t => {
  function blocked() { throw new Error('Storage disabled'); }
  useStorage(t, { getItem: blocked, setItem: blocked, removeItem: blocked });
  const requests = await loadRequests();
  const first = requests.createMaintenanceRequest('save_redis_snapshot', null);
  const second = requests.createMaintenanceRequest('save_redis_snapshot', null);
  assert.match(first.request_id, /^[a-f0-9]{32}$/);
  assert.notEqual(first.request_id, second.request_id);
  assert.equal(first.expected_sha256, null);
  requests.rememberMaintenanceRequest(instance, first);
  assert.equal(requests.pendingMaintenanceRequest(instance), first);
  requests.clearMaintenanceRequests();
  assert.equal(requests.pendingMaintenanceRequest(instance), null);
});
