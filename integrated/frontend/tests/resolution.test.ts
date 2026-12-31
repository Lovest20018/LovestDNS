import test from 'node:test';
import assert from 'node:assert/strict';
import { diagnosticHash, parseDiagnosticRoute, queryRecordParams } from '../src/diagnosticRoute.ts';
import { failureLabel, resolutionSummary, validResolution } from '../src/queryRecords.ts';

test('cache hits never inflate forwarding success and missing data stays unknown', () => {
  assert.equal(resolutionSummary([]).success, null);
  assert.deepEqual(resolutionSummary([
    { route: 'mosdns_cache', count: 6, mean_upstream_ms: null },
    { route: 'mosdns_stale', count: 4, mean_upstream_ms: null },
    { route: 'unbound_raw', count: 3, mean_upstream_ms: 1.25 },
    { route: 'forward_failed', count: 1, mean_upstream_ms: 1000 },
  ]), { hits: 10, forwards: 3, failed: 1, success: 75 });
  assert.equal(validResolution({ route: 'mosdns_cache' }), true);
  assert.equal(validResolution({ route: 'mosdns_cache', upstream_ms: 1 }), false);
  assert.equal(validResolution({ route: 'other_upstream', upstream_ms: 0 }), true);
  assert.equal(validResolution({ route: 'constructor', upstream_ms: 0 }), false);
  assert.equal(validResolution({ route: 'unbound_raw', upstream_ms: NaN }), false);
});

test('failure drill-down retains the snapshot and separates old records from measured timeouts', () => {
  const route = parseDiagnosticRoute('#/diagnostics?tab=records&route=forward_failed&start=1&end=3601&snapshot=73&before=42');
  const params = queryRecordParams(parseDiagnosticRoute(diagnosticHash(route)));
  assert.equal(params.get('route'), 'forward_failed');
  assert.equal(params.get('snapshot'), '73');
  assert.equal(params.get('before'), '42');
  const trace = { route: 'forward_failed', upstream_ms: 2000 } as const;
  assert.match(failureLabel(trace), /未知/);
  assert.equal(validResolution({ ...trace, failure: { reason: 'timeout', channel: 'dnscrypt' } }), true);
  assert.equal(validResolution({ ...trace, failure: { reason: 'timeout', channel: 'other_upstream', code: 3 } }), false);
});

test('phase 3 route groups and trigger drill-down retain the snapshot', () => {
  const route = parseDiagnosticRoute('#/diagnostics?tab=records&route=custom_forward&trigger=auto_forward&start=1&end=3601&snapshot=73');
  const params = queryRecordParams(parseDiagnosticRoute(diagnosticHash(route)));
  assert.equal(params.get('route'), 'custom_forward');
  assert.equal(params.get('trigger'), 'auto_forward');
  assert.equal(params.get('snapshot'), '73');
  assert.equal(parseDiagnosticRoute('#/diagnostics?tab=records&route=unsafe').route, undefined);
});


test('new paths and channels accept fixed evidence only', () => {
  for (const channel of ['cn_fallback', 'custom_forward']) {
    assert.equal(validResolution({ route: 'forward_failed', upstream_ms: 2, failure: { reason: 'timeout', channel } }), true);
  }
  assert.equal(validResolution({ route: 'mosdns_stale', trigger: 'auto_forward' }), false);
  assert.equal(validResolution({ route: 'cn_fallback', upstream_ms: 2, trigger: 'constructor' }), false);
  assert.equal(validResolution({ route: 'custom_forward', upstream_ms: 2, addr: 'private' }), false);
  assert.equal(validResolution({ route: 'custom_forward', upstream_ms: 2, trigger: 'force_forward_list' }), true);
  for (const key of ['cn', 'cache', 'dnscrypt', 'dnscrypt_group', 'other', 'unknown', 'cn_fallback']) {
    assert.equal(parseDiagnosticRoute('#/diagnostics?tab=records&route=' + key).route, key);
  }
});

test('local answers have no upstream and do not inflate forwarding counts', () => {
  for (const route of ['local_policy', 'local_hosts'] as const) {
    assert.equal(validResolution({ route }), true);
    assert.equal(validResolution({ route, upstream_ms: 0 }), false);
    assert.equal(validResolution({ route, trigger: 'non_a_aaaa' }), false);
    assert.equal(validResolution({ route: 'forward_failed', upstream_ms: 1,
      failure: { channel: route, reason: 'timeout' } }), false);
    assert.equal(resolutionSummary([{ route, count: 5, mean_upstream_ms: null }]).success, null);
  }
});

test('elapsed filter and explicit hour presets survive the diagnostic URL and pagination', () => {
  const hash = '#/diagnostics?tab=records&minMs=1000&range=1&start=2&end=3602&snapshot=51&before=32&decision=pass';
  const route = parseDiagnosticRoute(hash);
  assert.equal(route.range, 1);
  assert.equal(parseDiagnosticRoute(hash.replace('range=1', 'range=24')).range, undefined);
  const restored = parseDiagnosticRoute(diagnosticHash(route));
  assert.deepEqual(restored, route);
  const params = queryRecordParams(restored);
  assert.equal(params.get('min_elapsed_ms'), '1000');
  assert.equal(params.get('before'), '32');
  assert.equal(params.get('snapshot'), '51');
  assert.equal(params.has('range'), false);
  assert.equal(parseDiagnosticRoute(hash, '', false).minMs, undefined);
  for (const invalid of ['-1', '1.2', '30001', '']) {
    assert.equal(parseDiagnosticRoute(hash.replace('1000', invalid)).minMs, undefined);
  }
  assert.equal(parseDiagnosticRoute(hash.replace('1000', '0')).minMs, 0);
});

test('phase durations are optional and bounded, timeout requires a check', () => {
  const base = { route: 'custom_forward', upstream_ms: 5, trigger: 'auto_forward' };
  assert.equal(validResolution({ ...base, auto_check_ms: 302, check_timeout: true, check_result: 'timeout', response_origin: 'upstream', prefer_ipv4_ms: 312 }), true);
  assert.equal(validResolution({ route: 'cn_fallback', upstream_ms: 14, trigger: 'cn_fallback', response_origin: 'upstream', cn_negative_votes: 2, raw_wait_ms: 11.2 }), true);
  assert.equal(validResolution({ route: 'local_policy', prefer_ipv4_ms: 12, response_origin: 'policy', cn_aaaa_shadow: 'hit' }), true);
  assert.equal(validResolution({ ...base, check_timeout: true }), false);
  assert.equal(validResolution({ ...base, check_result: 'timeout' }), false);
  assert.equal(validResolution({ ...base, response_origin: 'bogus' }), false);
  assert.equal(validResolution({ ...base, response_origin: 'cache' }), false);
  assert.equal(validResolution({ route: 'mosdns_cache', response_origin: 'failure_synthesized' }), false);
  assert.equal(validResolution({ route: 'mosdns_cache', response_origin: 'cache' }), true);
  assert.equal(validResolution({ route: 'local_policy', response_origin: 'upstream' }), false);
  assert.equal(validResolution({ route: 'local_policy', raw_wait_ms: 1 }), false);
  assert.equal(validResolution({ route: 'mosdns_cache', cn_negative_votes: 2 }), false);
  assert.equal(validResolution({ route: 'dnscrypt', upstream_ms: 10, cn_negative_votes: 2 }), false);
  assert.equal(validResolution({ route: 'dnscrypt', upstream_ms: 10, raw_wait_ms: 5 }), false);
  assert.equal(validResolution({ ...base, cn_negative_votes: 0 }), false);
  assert.equal(validResolution({ ...base, cn_negative_votes: 17 }), false);
  assert.equal(validResolution({ ...base, raw_wait_ms: -1 }), false);
  assert.equal(validResolution({ ...base, cn_aaaa_shadow: 'unknown' }), false);
  assert.equal(validResolution({ ...base, prefer_ipv4_ms: -1 }), false);
  assert.equal(validResolution({ ...base, auto_check_ms: 30001 }), false);
});
