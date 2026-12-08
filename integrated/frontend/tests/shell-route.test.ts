import assert from 'node:assert/strict';
import test from 'node:test';
import { routeFromHash, sectionTitle } from '../src/shellRoute.ts';

test('unknown tabs and inherited property names resolve to a section title', () => {
  for (const tab of ['unknown', 'toString', 'constructor', '__proto__']) {
    for (const [path, fallback] of [['filter', 'records'], ['diagnostics', 'records'], ['settings', 'service'], ['system', 'status']]) {
      const route = routeFromHash('#/' + path + '?tab=' + tab);
      assert.equal(route.tab, fallback);
      assert.equal(typeof sectionTitle(route.page, tab), 'string');
    }
  }
});
