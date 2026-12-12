import test from 'node:test';
import assert from 'node:assert/strict';
import { resolutionSummary, validResolution } from '../src/queryRecords.ts';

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
