import assert from 'node:assert/strict';
import test from 'node:test';
import { pollWhileVisible } from '../src/visiblePolling.ts';
import { reuseIfEqual } from '../src/reuseIfEqual.ts';

test('visibility changes stop and resume polling without overlapping an active read', async (context) => {
  context.mock.timers.enable({ apis: ['setTimeout'] });
  const visibility = Object.assign(new EventTarget(), { hidden: false });
  function setHidden(hidden: boolean) {
    visibility.hidden = hidden;
    visibility.dispatchEvent(new Event('visibilitychange'));
  }
  let calls = 0;
  let finish = () => {};
  const stop = pollWhileVisible(visibility, () => {
    calls++;
    return new Promise<void>(resolve => { finish = resolve; });
  }, () => 100, false);
  context.mock.timers.tick(50);
  setHidden(true);
  context.mock.timers.tick(1000);
  assert.equal(calls, 0);
  setHidden(false);
  assert.equal(calls, 1);
  setHidden(true);
  setHidden(false);
  assert.equal(calls, 1);
  finish();
  await Promise.resolve();
  context.mock.timers.tick(100);
  assert.equal(calls, 2);
  setHidden(true);
  finish();
  await Promise.resolve();
  context.mock.timers.tick(1000);
  assert.equal(calls, 2);
  stop();
  setHidden(false);
  assert.equal(calls, 2);
});

test('unchanged JSON responses keep their reference', () => {
  const previous = { tasks: [{ id: 'a', result: { verified: false } }] };
  assert.equal(reuseIfEqual(previous, structuredClone(previous)), previous);
  const next = { tasks: [{ id: 'a', result: { verified: true } }] };
  assert.equal(reuseIfEqual(previous, next), next);
});
