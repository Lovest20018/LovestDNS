import { register } from 'node:module';

export function apiResponse(data: unknown) {
  return Response.json({ data, meta: { api_version: '1', request_id: 'test-id' } });
}

// Load the actual application module with only its UI dependencies replaced.
// The stubs run in the test's thread, so their exports can use test globals.
export function stubImports(parent: URL, sources: Record<string, string>) {
  const stubs = Object.fromEntries(Object.entries(sources)
    .map(([name, source]) => [name, 'data:text/javascript,' + encodeURIComponent(source)]));
  const loader = 'export function resolve(name, context, next) {' +
    '  const url = context.parentURL === ' + JSON.stringify(parent.href) + ' && ' + JSON.stringify(stubs) + '[name];' +
    '  return url ? { url, shortCircuit: true } : next(name, context);' +
    '}';
  register('data:text/javascript,' + encodeURIComponent(loader), import.meta.url);
}

export const recording = {
  enabled: true, active: true, phase: 'recording', reason: null, sampled_at: 200, retained_rows: 1,
  database_bytes: 4096, counters: { captured: 1 }, queue_depth: 0,
  endpoints: [{ address: '127.0.0.1', port: 53, transport: 'udp', component: 'mosdns' }],
  limits: { retention_seconds: 3600, rows: 1000, storage_bytes: 8192, database_bytes: 8192 },
};
