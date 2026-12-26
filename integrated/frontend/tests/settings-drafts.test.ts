import test from 'node:test';
import assert from 'node:assert/strict';
import { retainSourceDrafts } from '../src/filterApi.ts';

test('only an authoritative subscription list discards drafts for missing IDs', () => {
  const drafts = new Map([['a', 1], ['b', 2]]);
  const source = { id: 'b', name: 'b', host: '', enabled: false, interval: 3600, updated: 0,
    parse: { valid: 1, duplicates: 0, ignored: 0, unsupported: 0, invalid: 0, protected: 0 } };
  assert.equal(retainSourceDrafts(drafts, { available: false, sources: [] }), drafts);
  const kept = retainSourceDrafts(drafts, { available: true, sources: [source] });
  assert.deepEqual([...kept], [['b', 2]]);
  assert.equal(retainSourceDrafts(kept, { available: true, sources: [source] }), kept);
  assert.equal(retainSourceDrafts(kept, { available: true, sources: [] }).size, 0);
});
