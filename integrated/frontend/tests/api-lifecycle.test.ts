import assert from 'node:assert/strict';
import test from 'node:test';
import { ApiError, setBrowserCsrf, suiteFetch } from '../src/suiteApi.ts';

const envelope = (data: unknown) => new Response(JSON.stringify({ data, meta: { api_version: '1', request_id: 'test-id' } }), { headers: { 'Content-Type': 'application/json' } });

test('request deadline remains active with an external abort signal', async (t) => {
  const original = globalThis.fetch;
  t.after(() => { globalThis.fetch = original; });
  globalThis.fetch = async (_url, init) => new Promise((_resolve, reject) => {
    const signal = init!.signal!;
    if (signal.aborted) reject(signal.reason);
    signal.addEventListener('abort', () => reject(signal.reason), { once: true });
  });
  const controller = new AbortController();
  // Keep the test loop alive while AbortSignal's unref'ed timer is pending.
  const keepAlive = setTimeout(() => {}, 1000);
  try {
    await assert.rejects(suiteFetch('/api/status', { signal: controller.signal, timeoutMs: 10 }), (error: ApiError) => error.code === 'TIMEOUT' && error.retryable);
    await assert.rejects(suiteFetch('/api/file/custom_env.ini', { signal: controller.signal, method: 'PUT', timeoutMs: 10 }), (error: ApiError) => error.code === 'RESULT_UNCONFIRMED' && !error.retryable);
  }
  finally { clearTimeout(keepAlive); }
  controller.abort(new DOMException('Unmounted', 'AbortError'));
  await assert.rejects(suiteFetch('/api/status', { signal: controller.signal }), { name: 'AbortError' });
});

test('parallel authentication failures trigger only one recovery check', async (t) => {
  const original = globalThis.fetch;
  const oldWindow = globalThis.window;
  const events = new EventTarget(); let expired = 0;
  events.addEventListener('lovestdns-auth-expired', () => expired++);
  Object.defineProperty(globalThis, 'window', { configurable: true, writable: true, value: events });
  t.after(() => { globalThis.fetch = original; Object.defineProperty(globalThis, 'window', { configurable: true, writable: true, value: oldWindow }); });
  setBrowserCsrf('fresh-session');
  globalThis.fetch = async () => new Response(JSON.stringify({ error: { code: 'UNAUTHORIZED', message: 'expired' } }), { status: 401 });
  await Promise.allSettled([suiteFetch('/api/status'), suiteFetch('/api/runtime'), suiteFetch('/api/capabilities')]);
  assert.equal(expired, 1);
  setBrowserCsrf('next-session');
  await assert.rejects(suiteFetch('/api/status'), (error: ApiError) => error.code === 'UNAUTHORIZED' && error.status === 401);
  assert.equal(expired, 2);
});

test('stale 401 from an older auth generation does not expire a newly restored session', async (t) => {
  const original = globalThis.fetch;
  const oldWindow = globalThis.window;
  const events = new EventTarget(); let expired = 0;
  events.addEventListener('lovestdns-auth-expired', () => expired++);
  Object.defineProperty(globalThis, 'window', { configurable: true, writable: true, value: events });
  t.after(() => { globalThis.fetch = original; Object.defineProperty(globalThis, 'window', { configurable: true, writable: true, value: oldWindow }); });
  setBrowserCsrf('old-session');
  let resolveStale!: (res: Response) => void;
  globalThis.fetch = () => new Promise<Response>((resolve) => { resolveStale = resolve; });
  const staleRequest = suiteFetch('/api/status');
  // Session re-authenticates before the older in-flight request settles with 401.
  setBrowserCsrf('reauthed-session');
  resolveStale(new Response(JSON.stringify({ error: { code: 'UNAUTHORIZED', message: 'stale' } }), { status: 401 }));
  await assert.rejects(staleRequest, (error: ApiError) => error.status === 401);
  assert.equal(expired, 0);
});

test('invalid successful envelopes and malformed resource data become isolated API errors', async (t) => {
  const original = globalThis.fetch;
  t.after(() => { globalThis.fetch = original; });
  for (const body of [{ unexpected: true }, { data: null }, { data: {}, meta: { api_version: '2' } }]) {
    globalThis.fetch = async () => new Response(JSON.stringify(body));
    await assert.rejects(suiteFetch('/api/status'), (error: ApiError) => error.code === 'INVALID_RESPONSE');
  }
  globalThis.fetch = async () => envelope({ schema_version: 99 });
  await assert.rejects(suiteFetch('/api/runtime'), (error: ApiError) => error.code === 'INVALID_RESPONSE');
  globalThis.fetch = async () => new Response('<html>proxy error</html>');
  await assert.rejects(suiteFetch('/api/status'), ApiError);
  globalThis.fetch = async () => new Response(JSON.stringify({ error: { code: 'SAVE_UNCONFIRMED', message: 'check file', details: { revision: 'new' } }, meta: { request_id: 'save-1234' } }), { status: 503 });
  await assert.rejects(suiteFetch('/api/file/custom_env.ini'), (error: ApiError) => error.code === 'SAVE_UNCONFIRMED' && error.requestId === 'save-1234' && !error.retryable);
});

test('malformed optional listener data and configuration revisions are rejected', async (t) => {
  const original = globalThis.fetch;
  t.after(() => { globalThis.fetch = original; });
  const runtime = { schema_version: 1, sampled_at: 100, ready: true, core_healthy: true, components: {}, layers: {} };
  globalThis.fetch = async () => envelope(runtime);
  await suiteFetch('/api/runtime'); // Older collectors remain compatible.
  const dns = { source: 'linux_process_sockets', scope: 'service_network_namespace', mode: 'automatic',
    entry_component: 'mosdns', client_path_verified: false, listeners: {}, advertised_ip: '2001:db8::1',
    socks_enabled: false, configured_port: 53 };
  const warning = { code: 'missing_loopback_udp', port: 5304 };
  globalThis.fetch = async () => envelope({ ...runtime, compatibility_templates: ['redis.conf'],
    dns, forward_listener_warning: warning, layers: { forward: { available: true, cumulative_hit_ratio: 0, expired_reuse_ratio: .5, effective_hit_ratio: .5 } } });
  await suiteFetch('/api/runtime');
  for (const patch of [{ compatibility_templates: ['/private'] }, { forward_listener_warning: { ...warning, port: 0 } },
    { dns: { ...dns, advertised_ip: '::' } }, { dns: { ...dns, socks_enabled: 0 } }, { dns: { ...dns, configured_port: 65536 } },
    { layers: { recursive: { available: true, expired_reuse_ratio: -.1 } } },
    { layers: { recursive: { available: true, effective_hit_ratio: true } } },
    { layers: { recursive: { available: true, cumulative_hit_ratio: 1.1 } } }]) {
    globalThis.fetch = async () => envelope({ ...runtime, ...patch });
    await assert.rejects(suiteFetch('/api/runtime'), (error: ApiError) => error.code === 'INVALID_RESPONSE');
  }
  globalThis.fetch = async () => envelope({ ...runtime, dns: { listeners: [] } });
  await assert.rejects(suiteFetch('/api/runtime'), (error: ApiError) => error.code === 'INVALID_RESPONSE');
  globalThis.fetch = async () => envelope({ files: [{ filename: 'custom_env.ini', revision: null, state: 'recorded' }] });
  await assert.rejects(suiteFetch('/api/config/state'), (error: ApiError) => error.code === 'INVALID_RESPONSE');
});

test('template diagnostics constrain commands, memory values and preview rows', async t => {
  const original = globalThis.fetch;
  t.after(() => { globalThis.fetch = original; });
  const url = '/api/runtime/compatibility-templates';
  const memory = { used_memory_bytes: null, current_maxmemory_bytes: 1572864000, target_maxmemory_bytes: 943718400,
    cache_budget_mb: 4096, memory_risk: true, recommended_budget_mb: 6144 };
  const item = { name: 'redis.conf', command: 'sudo lovestdns-labctl templates reset redis.conf',
    semantic_diff: [{ kind: 'remove', text: 'maxmemory {MEM4}' }], redis_memory: memory };
  globalThis.fetch = async () => envelope({ templates: [item] });
  await suiteFetch(url);
  for (const patch of [{ name: '../redis.conf' }, { command: item.command + ' --force' },
    { command: 'sudo lovestdnsctl templates reset mosdns.yaml' }, { redis_memory: { ...memory, used_memory_bytes: -1 } },
    { semantic_diff: [{ kind: 'arbitrary', text: '' }] }, { semantic_diff: Array(50).fill(item.semantic_diff[0]) }]) {
    globalThis.fetch = async () => envelope({ templates: [{ ...item, ...patch }] });
    await assert.rejects(suiteFetch(url), (error: ApiError) => error.code === 'INVALID_RESPONSE');
  }
});
