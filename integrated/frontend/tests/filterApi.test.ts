import assert from 'node:assert/strict';
import test from 'node:test';
import { checkFilter, filterState, readFilterTask, submitFilter } from '../src/filterApi.ts';
import { apiResponse } from './support.ts';

const job = { id: 'test-job', action: 'configure', phase: 'pending', message: '' };
const state = { enabled: true, local_rules: '', block_mode: 'zero_ip', block_ttl: 300, sources: [], allow: {}, rules: 0, revision: '',
  mode: 'mosdns', available: true, live_revision: '', live_enabled: true, draft: null, jobs: [job] };
const invalid = { code: 'INVALID_RESPONSE', retryable: false };

function useWindow(t: { after: (callback: () => void) => void }, value: object) {
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'window');
  Object.defineProperty(globalThis, 'window', { configurable: true, value });
  t.after(() => {
    if (previous) Object.defineProperty(globalThis, 'window', previous);
    else Reflect.deleteProperty(globalThis, 'window');
  });
}

test('validates filter state, decisions and the submission receipt', async t => {
  const controller = new AbortController();
  let payload: unknown = state;
  const request = t.mock.method(globalThis, 'fetch', async () => apiResponse(payload));
  assert.deepEqual(await filterState(controller.signal), state);
  for (const bad of [{ ...state, jobs: [{ ...job, phase: 'unknown' }] },
    { ...state, sources: [{ id: 'bad-source', parse: [] }] }, { ...state, allow: { 'example.test': -1 } }]) {
    payload = bad;
    await assert.rejects(filterState(controller.signal), invalid);
  }
  payload = { domain: 'test.example', action: 'block', revision: '', rule: 'test.example', source: 'local' };
  assert.deepEqual(await checkFilter('test.example', controller.signal), payload);
  payload = { domain: 'test.example', action: 'allow', revision: '' };
  await assert.rejects(checkFilter('test.example', controller.signal), invalid);
  payload = { domain: 'test.example', action: 'disabled', revision: '' };
  assert.deepEqual(await checkFilter('test.example', controller.signal), payload);
  const action = { action: 'configure', enabled: true, local_rules: '', block_mode: 'nxdomain', block_ttl: 0 } as const;
  payload = { id: job.id };
  assert.deepEqual(await submitFilter(action, 'revision', controller.signal), payload);
  const [url, init] = request.mock.calls.at(-1)!.arguments as [string, RequestInit];
  assert.equal(url, '/api/v1/dns-filter/actions');
  assert.deepEqual(JSON.parse(String(init.body)), { ...action, revision: 'revision' });
  payload = { id: null };
  await assert.rejects(submitFilter(action, 'revision', controller.signal), invalid);
});

test('requires a supported response mode and integer TTL, including when REFUSED is active', async t => {
  let payload: unknown;
  t.mock.method(globalThis, 'fetch', async () => apiResponse(payload));
  for (const block_mode of ['zero_ip', 'refused', 'nxdomain']) {
    for (const block_ttl of [0, 300, 86400]) {
      payload = { ...state, block_mode, block_ttl };
      assert.deepEqual(await filterState(), payload);
    }
    for (const block_ttl of [undefined, null, '300', false, -1, 1.5, 86401]) {
      payload = { ...state, block_mode, block_ttl };
      await assert.rejects(filterState(), invalid);
    }
  }
  for (const block_mode of [undefined, 'REFUSED', 'pass', null, ['refused']]) {
    payload = { ...state, block_mode };
    await assert.rejects(filterState(), invalid);
  }
});

test('retries transient filter reads and polls until the task completes', async t => {
  const delays: number[] = [];
  useWindow(t, { setTimeout: (callback: () => void, ms: number) => { delays.push(ms); queueMicrotask(callback); } });
  const done = { ...job, phase: 'succeeded', message: 'complete' };
  const completed = { ...state, jobs: [done] };
  const responses = [
    Response.json({ error: { message: 'retry' } }, { status: 503 }),
    apiResponse(state),
    apiResponse(completed),
  ];
  const request = t.mock.method(globalThis, 'fetch', async () => responses.shift()!);
  const published: unknown[] = [];
  const result = await readFilterTask(job.id, new AbortController().signal, value => published.push(value));
  assert.deepEqual(delays, [3000, 750]);
  assert.deepEqual(result, { state: completed, job: done });
  assert.deepEqual(published, [state, completed]);
  assert.equal(request.mock.callCount(), 3);
});

test('abort clears a scheduled poll without issuing another fetch', async t => {
  const controller = new AbortController();
  const reason = new DOMException('Route changed', 'AbortError');
  const cleared: number[] = [];
  useWindow(t, {
    setTimeout: (_callback: () => void, ms: number) => {
      assert.equal(ms, 750);
      queueMicrotask(() => controller.abort(reason));
      return 17;
    },
    clearTimeout: (timer: number) => cleared.push(timer),
  });
  const request = t.mock.method(globalThis, 'fetch', async () => apiResponse(state));
  await assert.rejects(readFilterTask(job.id, controller.signal, () => {}), error => error === reason);
  assert.deepEqual(cleared, [17]);
  assert.equal(request.mock.callCount(), 1);
});

test('a malformed response, missing task or in-flight abort stops the poll', async t => {
  useWindow(t, { setTimeout: () => assert.fail('Unexpected retry') });
  let payload: unknown = {};
  const abort = new AbortController();
  let abortInFlight = false;
  const request = t.mock.method(globalThis, 'fetch', async () => {
    if (abortInFlight) abort.abort(new DOMException('Unmount', 'AbortError'));
    return apiResponse(payload);
  });
  await assert.rejects(readFilterTask(job.id, new AbortController().signal, () => assert.fail('Published invalid state')), invalid);
  payload = { ...state, jobs: [] };
  await assert.rejects(readFilterTask(job.id, new AbortController().signal, () => {}), /过滤任务状态已失效/);
  abortInFlight = true;
  payload = state;
  await assert.rejects(readFilterTask(job.id, abort.signal, () => assert.fail('Published after abort')), { name: 'AbortError' });
  assert.equal(request.mock.callCount(), 3);
});
