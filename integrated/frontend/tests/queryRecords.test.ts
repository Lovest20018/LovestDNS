import assert from 'node:assert/strict';
import test from 'node:test';
import { querySummary, recentQueries, recordingValid } from '../src/queryRecords.ts';
import { apiResponse, recording } from './support.ts';

const signal = new AbortController().signal;
const revision = 'a'.repeat(64);
const event = { id: 'event', sequence: 1, observed_at: 18, source_ip: '192.0.2.3', entry_address: '127.0.0.1',
  entry_port: 53, domain: 'test.example', record_type: 'A', transport: 'udp', outcome: 'response_observed',
  elapsed_ms: 2, rcode: 'NOERROR', addresses: ['192.0.2.4'], addresses_complete: true, same_key_packets: 1 };

test('rejects malformed recording status and nonnumeric counters', () => {
  assert.equal(recordingValid(recording), true);
  assert.equal(recordingValid({ ...recording, phase: 'ready' }), false);
  assert.equal(recordingValid({ ...recording, counters: { bad: -1 } }), false);
  assert.equal(recordingValid({ ...recording, endpoints: [{ ...recording.endpoints[0], port: '53' }] }), false);
});

test('validates query pages, device revisions and recorded filter decisions', async t => {
  const params = new URLSearchParams('device_id=' + 'd'.repeat(32));
  const valid = { instance_id: 'instance', status: recording, next_before: null, device_revision: revision,
    events: [{ ...event, filter: { action: 'block', revision, rule: 'test.example', source: 'local' } }] };
  let payload: unknown = valid;
  t.mock.method(globalThis, 'fetch', async (path: string) => {
    assert.equal(path, '/api/v1/query-records?' + params);
    return apiResponse(payload);
  });
  assert.deepEqual(await recentQueries(params, signal), valid);
  for (const bad of [
    { ...valid, device_revision: undefined }, { ...valid, next_before: -1 },
    { ...valid, events: Array.from({ length: 101 }, () => event) },
    { ...valid, events: [{ ...event, filter: { action: 'block', revision } }] },
    { ...valid, events: [{ ...event, addresses: [42] }] },
  ]) {
    payload = bad;
    await assert.rejects(recentQueries(params, signal), /查询记录响应格式无效/);
  }
});

test('validates summary time ranges, bucket coverage and grouped device rankings', async t => {
  const device = 'a'.repeat(32);
  const bucket = { start: 0, end: 300, count: 1, coverage: 'complete' };
  const valid = {
    instance_id: 'instance', status: recording, start: 0, end: 3600, snapshot: 1, total: 1, source_count: 1,
    latency_samples: 1, latency_scopes: { passive_entry_packet_interval: 1 }, p95_ms: 2,
    buckets: Array.from({ length: 12 }, (_, index) => ({ ...bucket, start: 300 * index, end: 300 * (1 + index) })),
    domains: [{ value: 'test.example', count: 1 }], sources: [], evaluated: 1, blocked: 0, blocked_sources: [],
    catalog_revision: revision, device_sources: [{ value: device, count: 1, device_id: device, name: 'Client', binding_revision: revision }],
  };
  let payload: unknown = valid;
  t.mock.method(globalThis, 'fetch', async (path: string) => {
    assert.equal(path, '/api/v1/query-records/summary?hours=1&group=devices');
    return apiResponse(payload);
  });
  assert.deepEqual(await querySummary(1, signal), valid);
  for (const bad of [
    { ...valid, end: 3601 }, { ...valid, buckets: valid.buckets.slice(1) },
    { ...valid, buckets: [{ ...bucket, coverage: 'missing' }, ...valid.buckets.slice(1)] },
    { ...valid, latency_scopes: { invalid: -1 } }, { ...valid, p95_ms: -1 },
    { ...valid, device_sources: [{ ...valid.device_sources[0], value: '192.0.2.3' }] },
  ]) {
    payload = bad;
    await assert.rejects(querySummary(1, signal), /解析概览响应格式无效/);
  }
});
