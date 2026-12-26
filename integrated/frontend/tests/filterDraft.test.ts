import assert from 'node:assert/strict';
import test from 'node:test';
import { editFilterDraft, filterDraft, validTtlInput } from '../src/filterDraft.ts';

const saved = { revision: '', enabled: true, local_rules: '', block_mode: 'zero_ip', block_ttl: 300 } as const;

test('editing rules keeps upgraded REFUSED and its saved TTL, reverting all changes clears the draft', () => {
  const upgraded = { ...saved, revision: 'old', block_mode: 'refused', block_ttl: 600 } as const;
  const form = filterDraft(upgraded);
  const rules = editFilterDraft(upgraded, form, { local_rules: 'ad.test' })!;
  assert.deepEqual(rules, { ...upgraded, local_rules: 'ad.test', ttlInput: '600' });
  const mode = editFilterDraft(upgraded, rules, { block_mode: 'nxdomain', local_rules: '' })!;
  assert.equal(mode.block_ttl, 600);
  assert.equal(editFilterDraft(upgraded, mode, { block_mode: 'refused' }), null);
});

test('zero and maximum TTL survive REFUSED, invalid text never overwrites the last valid TTL', () => {
  const form = filterDraft(saved);
  for (const ttlInput of ['0', '86400']) {
    const changed = editFilterDraft(saved, form, { ttlInput })!;
    assert.equal(changed.block_ttl, Number(ttlInput));
    assert.equal(editFilterDraft(saved, changed, { ttlInput: '300' }), null);
    const refused = editFilterDraft(saved, changed, { block_mode: 'refused' })!;
    assert.deepEqual(editFilterDraft(saved, refused, { block_mode: 'zero_ip' }), changed);
    for (const text of ['', ' ', '-1', '1e3', '0.5', '86401', '12s']) {
      const invalid = editFilterDraft(saved, changed, { ttlInput: text })!;
      assert.equal(validTtlInput(invalid.ttlInput), false);
      assert.deepEqual(editFilterDraft(saved, invalid, { block_mode: 'refused' }), refused);
    }
  }
});

test('editing across a revision change requires explicit review before adopting the new revision', () => {
  const draft = editFilterDraft(saved, filterDraft(saved), { block_mode: 'nxdomain', ttlInput: '30' })!;
  const next = { ...saved, revision: 'next', block_mode: 'nxdomain', block_ttl: 30 } as const;
  const conflict = editFilterDraft(next, draft, { enabled: false })!;
  assert.equal(conflict.revision, '');
  assert.deepEqual(editFilterDraft(next, conflict, { revision: next.revision }), { ...filterDraft(next), enabled: false });
  assert.equal(editFilterDraft(next, draft, { revision: next.revision }), null);
});
