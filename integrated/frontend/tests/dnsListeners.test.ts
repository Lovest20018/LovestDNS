import assert from 'node:assert/strict';
import test from 'node:test';
import { deviceDnsAddress, deviceIp, diagnosticTargets, dnsAddress, entryListeners } from '../src/dnsListeners.ts';
import type { Capabilities, RuntimeSnapshot } from '../src/suiteApi.ts';

const caps = { dns_defaults: { server: '127.0.0.1', port: 15453 } } as Capabilities;
test('missing observations do not invent internal ports or LAN entry', () => {
  assert.deepEqual(entryListeners(null), []);
  assert.equal(diagnosticTargets(caps, null).length, 1);
  assert.equal(diagnosticTargets(caps, null)[0].port, 15453);
  assert.equal(dnsAddress('2001:db8::1', 53), '[2001:db8::1]:53');
});
test('device DNS prefers confirmed unicast, then configured IP, never a wildcard or loopback', () => {
  const wildcard = { address: '::', port: 53, family: 6, transport: 'udp', wildcard: true };
  const direct = { ...wildcard, address: '2001:db8::2', wildcard: false };
  const entry = (endpoints: typeof wildcard[], advertised_ip?: string, available = true) =>
    deviceDnsAddress({ dns: { advertised_ip, entry_component: 'mosdns', listeners: { mosdns: { available, endpoints } } } } as unknown as RuntimeSnapshot);
  assert.equal(entry([wildcard]), null);
  assert.equal(entry([direct], undefined, false), null);
  assert.equal(entry([{ ...direct, address: '::1' }]), null);
  assert.equal(entry([wildcard], '192.0.2.8')?.address, '192.0.2.8');
  assert.equal(entry([], '2001:db8::1')?.address, '2001:db8::1');
  assert.equal(entry([wildcard, direct], '192.0.2.8')?.address, direct.address);
  assert.equal(entry([{ ...wildcard, port: 15453 }], direct.address)?.address, '[2001:db8::2]:15453');
  for (const bad of ['localhost', '0.0.0.0', '127.0.0.2', '256.0.2.3', '::ffff:127.0.0.1', 'ff02::1', 'fe80::2', '224.0.0.1']) {
    assert.equal(deviceIp(bad), false);
  }
});

test('presets use owned listeners with protocol and wildcard loopback conversion', () => {
  const runtime = { dns: { entry_component: 'mosdns', listeners: {
    mosdns: { available: true, endpoints: [{ address: '::', port: 15453, transport: 'tcp', family: 6, wildcard: true }] },
    'unbound-raw': { available: false, endpoints: [{ address: '127.0.0.1', port: 5301, transport: 'udp', family: 4, wildcard: false }] },
    'unbound-forward': { available: true, endpoints: [{ address: 'fe80::1', port: 5304, transport: 'udp', family: 6, wildcard: false }] },
  } } } as unknown as RuntimeSnapshot;
  assert.equal(entryListeners(runtime)[0].address, '::');
  const targets = diagnosticTargets(caps, runtime);
  assert.equal(targets.length, 2);
  assert.equal(targets[1].server, '::1');
  assert.equal(targets[1].transport, 'tcp');
});
