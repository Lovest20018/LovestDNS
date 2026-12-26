import assert from 'node:assert/strict';
import test from 'node:test';
import { captureView, queryAnswer, responseLabel, unobserved } from '../src/queryCapture.ts';
import { diagnosticHash, parseDiagnosticRoute, queryRecordParams } from '../src/diagnosticRoute.ts';
import { recording } from './support.ts';

const packets = 'linux_passive_entry_packets';
const core = 'mosdns_entry_events';
function sample(counters: Record<string, number>, overrides = {}) {
  return { instance_id: 'a', status: { ...recording, source: packets, session_id: 'one', counters, ...overrides } };
}
const first = sample({ kernel_drops: 40, tcp_gaps: 5, queue_drops: 1, core_event_drops: 70 });
const next = { sampled_at: 205 };
const current = sample({ kernel_drops: 43, tcp_gaps: 6, queue_drops: 3, core_event_drops: 80 }, next);

test('first sample reports lifetime counters separately with no inferred change', () => {
  const view = captureView(first);
  assert.equal(view.method, '入口报文采集');
  assert.match(view.reason, /首次采样/);
  assert.equal(view.primary?.label, '报文采集丢弃');
  assert.equal(view.primary?.total, 40);
  assert.equal(view.primary?.delta, null);
  assert.deepEqual(view.changes, []);
  assert.deepEqual(view.sections.filter(group => group.historical).map(group => group.name), ['核心事件']);
});

test('compare individual reported metrics in their own units and exclude the inactive source', () => {
  const view = captureView(current, first);
  assert.equal(view.since, 200);
  assert.equal(view.interval, '5 秒');
  assert.deepEqual(view.changes.map(row => [row.label, row.delta, row.unit]), [
    ['报文采集丢弃', 3, '个报文'], ['TCP 缺口', 1, '次'], ['队列丢弃', 2, '条'],
  ]);
  const inactive = view.sections.find(group => group.historical)?.rows[0];
  assert.equal(inactive?.total, 80);
  assert.equal(inactive?.delta, null);
});

test('manual refresh uses the actual interval and a newly reported metric has no baseline', () => {
  const view = captureView(sample({ kernel_drops: 45, storage_drops: 3 }, { sampled_at: 320 }), first);
  assert.equal(view.interval, '120 秒');
  assert.deepEqual(view.changes.map(row => row.key), ['kernel_drops']);
  const storage = view.sections.flatMap(group => group.rows).find(row => row.key === 'storage_drops');
  assert.equal(storage?.total, 3);
  assert.equal(storage?.delta, null);
});

test('switching in either direction resets the comparison even with the same recorder session', () => {
  const switched = sample(current.status.counters, { ...next, source: core });
  const view = captureView(switched, first);
  assert.equal(view.method, 'MosDNS 核心事件');
  assert.equal(view.primary?.label, '核心事件丢弃');
  assert.equal(view.primary?.total, 80);
  assert.match(view.reason, /切换/);
  assert.deepEqual(view.changes, []);
  const later = sample({ ...current.status.counters, kernel_drops: 100, core_event_drops: 81 }, { sampled_at: 210, source: core });
  assert.deepEqual(captureView(later, switched).changes.map(row => [row.key, row.delta]), [['core_event_drops', 1]]);
  assert.deepEqual(captureView(sample(later.status.counters, { sampled_at: 215 }), later).changes, []);
});

test('reject comparisons across instances, session boundaries, counter resets and repeated or older samples', () => {
  for (const changed of [
    { ...current, instance_id: 'b' },
    ...[{ session_id: 'two' }, { session_id: undefined }, { session_id: '' }, { source: undefined },
      { source: 'other' }, { sampled_at: 200 }, { sampled_at: 190 }, { sampled_at: 0 },
      { counters: { ...current.status.counters, queue_drops: 0 } },
    ].map(fields => sample(current.status.counters, { ...next, ...fields })),
  ]) {
    const view = captureView(changed, first);
    assert.ok(view.reason);
    assert.equal(view.since, undefined);
    assert.equal(view.interval, '');
    assert.deepEqual(view.changes, []);
    assert.ok(view.sections.every(group => group.rows.every(row => row.delta === null)));
  }
  const reset = sample({ kernel_drops: 1 }, next);
  assert.equal(captureView(sample({ kernel_drops: 2 }, { sampled_at: 210 }), reset).primary?.delta, 1);
});

test('inactive states show history only, including when a stale source is present, and break continuity', () => {
  for (const fields of [
    { enabled: false, phase: 'disabled' }, { phase: 'starting' }, { phase: 'unavailable' }, { active: false },
  ]) {
    const stopped = sample(current.status.counters, { ...next, ...fields });
    const view = captureView(stopped, first);
    assert.equal(view.primary, undefined);
    assert.equal(view.sections.every(group => group.historical), true);
    assert.deepEqual(view.changes, []);
    assert.deepEqual(captureView(sample({ kernel_drops: 50 }, { sampled_at: 210 }), stopped).changes, []);
  }
});

test('missing counters cannot supply zeros, while reported zeros and unchanged values remain comparable', () => {
  const empty = captureView(sample({}, next), first);
  assert.equal(empty.primary, undefined);
  assert.equal(empty.sections.length, 0);
  assert.ok(empty.reason);
  const sparse = captureView(sample({ kernel_drops: 20, storage_errors: 1 }, next), sample({}));
  assert.equal(sparse.primary?.delta, null);
  assert.deepEqual(sparse.changes, []);
  const unchanged = captureView(sample({ kernel_drops: 0 }, next), sample({ kernel_drops: 0 }));
  assert.equal(unchanged.primary?.total, 0);
  assert.equal(unchanged.primary?.delta, 0);
  assert.equal(unchanged.reason, '');
  assert.deepEqual(unchanged.changes, []);
});

test('only explicit blocks mark the answer as locally blocked, regardless of the DNS response code', () => {
  for (const rcode of ['NOERROR', 'NXDOMAIN', 'REFUSED']) {
    const addresses = rcode === 'NOERROR' ? ['0.0.0.0'] : [];
    const event = { rcode, outcome: 'response_observed', answer_count: addresses.length, addresses, addresses_complete: true } as const;
    const answer = responseLabel(rcode) + ' · ' + (addresses[0] ?? '无记录（空应答）');
    assert.equal(queryAnswer(event), answer);
    for (const action of ['allow', 'pass', 'block'] as const) {
      assert.equal(queryAnswer({ ...event, filter: { action, revision: 'old' } }),
        (action === 'block' ? '本地拦截应答 · ' : '') + answer);
    }
  }
});

test('missing answer is a collection outcome, separate from DNS response codes and empty answers', () => {
  const event = { rcode: null, answer_count: null, addresses: [], addresses_complete: false };
  assert.equal(queryAnswer({ ...event, outcome: 'no_response_observed' }), '未采集到应答');
  assert.equal(queryAnswer({ ...event, outcome: 'response_observed', rcode: 'SERVFAIL', answer_count: 0 }), '解析失败（SERVFAIL） · 无记录（空应答）');
  assert.equal(queryAnswer({ ...event, outcome: 'response_observed', rcode: 'NOERROR', answer_count: 0,
    resolution: { route: 'local_policy' } }), '无错误（NOERROR） · 策略空应答');
  assert.equal(responseLabel('no_response_observed'), unobserved);
  assert.equal(responseLabel('NXDOMAIN'), '域名不存在（NXDOMAIN）');
  const route = parseDiagnosticRoute('#/diagnostics?tab=records&response=no_response_observed');
  assert.equal(queryRecordParams(parseDiagnosticRoute(diagnosticHash(route))).get('response'), 'no_response_observed');
});
