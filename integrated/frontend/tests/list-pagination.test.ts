import assert from 'node:assert/strict';
import test from 'node:test';
import { pageWindow } from '../src/pagination.ts';

test('pages keep their original offsets and clamp after deletions', () => {
  assert.deepEqual(pageWindow(120, 2), { page: 2, pages: 3, start: 50, end: 100 });
  assert.deepEqual(pageWindow(120, 3), { page: 3, pages: 3, start: 100, end: 120 });
  assert.deepEqual(pageWindow(50, 2), { page: 1, pages: 1, start: 0, end: 50 });
  assert.deepEqual(pageWindow(0, 2), { page: 1, pages: 1, start: 0, end: 0 });
});
