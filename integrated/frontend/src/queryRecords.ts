import { suiteFetch } from './suiteApi.ts';
import type { FilterDecision } from './filterApi';

export const resolutionLabels = {
  mosdns_cache: 'MosDNS 缓存', mosdns_stale: 'MosDNS 过期缓存',
  unbound_raw: 'Unbound 递归入口', unbound_forward: 'Unbound 转发入口',
  dnscrypt: 'DNSCrypt', dnscrypt_socks: 'DNSCrypt 代理',
  other_upstream: '其他上游', forward_failed: '转发失败',
};
type Route = keyof typeof resolutionLabels;
type Resolution = { route: Route; upstream_ms?: number };
type PathCount = { route: Route; count: number; mean_upstream_ms: number | null };

export function isCacheRoute(route: Route) {
  return route === 'mosdns_cache' || route === 'mosdns_stale';
}

export function resolutionSummary(paths: PathCount[]) {
  let hits = 0, forwards = 0, failed = 0;
  for (const { route, count } of paths) {
    if (isCacheRoute(route)) hits += count;
    else if (route === 'forward_failed') failed += count;
    else forwards += count;
  }
  return { hits, forwards, failed, success: forwards + failed ? 100 * forwards / (forwards + failed) : null };
}

export interface QueryEvent {
  id: string; sequence: number; observed_at: number; response_at: number | null;
  source_ip: string; source_port: number; entry_address: string; entry_port: number;
  component: string; transport: 'udp' | 'tcp'; domain: string; record_type: string;
  same_key_packets: number; rcode: string | null; answer_count: number | null;
  addresses: string[]; addresses_complete: boolean; truncated: boolean | null;
  elapsed_ms: number | null; outcome: 'response_observed' | 'no_response_observed';
  branch: null; cache_hit: null; timing_scope: 'passive_entry_packet_interval' | 'mosdns_entry_processing';
  filter?: FilterDecision;
  resolution?: Resolution;
}
export interface QueryRecording {
  enabled: boolean; active: boolean; phase: 'disabled' | 'starting' | 'recording' | 'unavailable';
  reason: string | null; sampled_at: number; retained_rows: number; database_bytes: number;
  counters: Record<string, number>; queue_depth: number;
  endpoints: { address: string; port: number; transport: string; component: string }[];
  limits: { retention_seconds: number; rows: number; storage_bytes: number; database_bytes: number };
  source?: 'linux_passive_entry_packets' | 'mosdns_entry_events';
}
export interface QueryRecords {
  instance_id: string; status: QueryRecording; events: QueryEvent[]; next_before: number | null;
  history_changed?: boolean;
  snapshot?: number;
  device_revision?: string;
}
export interface QueryBucket { start: number; end: number; count: number; coverage: 'complete' | 'partial' | 'unknown' }
export interface QueryRank { value: string; count: number }
export interface QueryDeviceRank extends QueryRank { device_id?: string; name?: string; binding_revision?: string }
export interface QuerySummary {
  instance_id: string; status: QueryRecording; start: number; end: number; snapshot: number;
  total: number; source_count: number; latency_samples: number; latency_scopes: Record<string, number>; p95_ms: number | null;
  p99_ms?: number | null; resolution_paths?: PathCount[];
  buckets: QueryBucket[]; domains: QueryRank[]; sources: QueryRank[];
  evaluated: number; blocked: number; blocked_sources: QueryRank[];
  device_sources?: QueryDeviceRank[]; blocked_device_sources?: QueryDeviceRank[];
  catalog_revision?: string;
}

const object = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object' && !Array.isArray(value);
const number = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value >= 0;
const routeName = (value: unknown): value is Route => typeof value === 'string' && Object.hasOwn(resolutionLabels, value);
const duration = (value: unknown) => number(value) && value <= 30000;
export function validResolution(value: unknown) {
  return object(value) && routeName(value.route)
    && (isCacheRoute(value.route) ? value.upstream_ms === undefined : duration(value.upstream_ms));
}
const revision = (value: unknown): value is string => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
export function recordingValid(value: unknown): value is QueryRecording {
  return object(value) && typeof value.enabled === 'boolean' && typeof value.active === 'boolean'
    && ['disabled', 'starting', 'recording', 'unavailable'].includes(String(value.phase))
    && number(value.sampled_at) && number(value.retained_rows) && number(value.database_bytes)
    && object(value.counters) && Object.values(value.counters).every(number) && Array.isArray(value.endpoints)
    && value.endpoints.every(e => object(e) && typeof e.address === 'string' && number(e.port) && typeof e.transport === 'string' && typeof e.component === 'string')
    && object(value.limits) && ['retention_seconds', 'rows', 'storage_bytes', 'database_bytes'].every(k => object(value.limits) && number(value.limits[k]));
}
export async function recentQueries(params: URLSearchParams, signal: AbortSignal): Promise<QueryRecords> {
  const value = await suiteFetch<QueryRecords>(`/api/v1/query-records?${params}`, { signal });
  if (typeof value.instance_id !== 'string' || !recordingValid(value.status) || !Array.isArray(value.events) || value.events.length > 100
    || !(value.next_before === null || number(value.next_before))
    || (params.has('device_id') && !revision(value.device_revision))
    || !value.events.every(e => object(e) && typeof e.id === 'string' && number(e.sequence) && number(e.observed_at)
      && typeof e.domain === 'string' && typeof e.source_ip === 'string' && typeof e.entry_address === 'string'
      && number(e.entry_port) && typeof e.record_type === 'string' && ['udp', 'tcp'].includes(String(e.transport))
      && ['response_observed', 'no_response_observed'].includes(String(e.outcome))
      && (e.elapsed_ms === null || number(e.elapsed_ms)) && (e.rcode === null || typeof e.rcode === 'string')
      && Array.isArray(e.addresses) && e.addresses.length <= 4 && e.addresses.every(a => typeof a === 'string')
      && typeof e.addresses_complete === 'boolean' && number(e.same_key_packets)
      && (e.resolution === undefined || validResolution(e.resolution))
      && (e.filter === undefined || object(e.filter) && ['block', 'allow', 'pass'].includes(String(e.filter.action))
        && typeof e.filter.revision === 'string'
        && (e.filter.action === 'pass' || typeof e.filter.rule === 'string' && typeof e.filter.source === 'string')))) throw new Error('查询记录响应格式无效');
  return value;
}

export async function querySummary(hours: 1 | 24, signal: AbortSignal): Promise<QuerySummary> {
  const value = await suiteFetch<QuerySummary>('/api/v1/query-records/summary?hours=' + hours + '&group=devices', { signal });
  const validRank = (items: unknown) => Array.isArray(items) && items.length <= 10
    && items.every(item => object(item) && typeof item.value === 'string' && number(item.count));
  const validDeviceRank = (items: QueryDeviceRank[] | undefined) => items === undefined
    || (validRank(items) && items.every(item => item.device_id === undefined
      || (/^[a-f0-9]{32}$/.test(item.device_id) && item.value === item.device_id && typeof item.name === 'string'
        && revision(item.binding_revision))));
  if (!object(value) || typeof value.instance_id !== 'string' || !recordingValid(value.status)
    || ![value.start, value.end, value.snapshot, value.total, value.source_count, value.latency_samples,
      value.evaluated, value.blocked].every(number)
    || value.end - value.start !== hours * 3600 || !(value.p95_ms === null || number(value.p95_ms))
    || !object(value.latency_scopes) || !Object.values(value.latency_scopes).every(number)
    || !(value.p99_ms == null || number(value.p99_ms))
    || (value.resolution_paths !== undefined && (!Array.isArray(value.resolution_paths)
      || value.resolution_paths.length > Object.keys(resolutionLabels).length
      || !value.resolution_paths.every(row => object(row) && routeName(row.route) && number(row.count)
        && (isCacheRoute(row.route) ? row.mean_upstream_ms === null : duration(row.mean_upstream_ms)))))
    || !Array.isArray(value.buckets) || value.buckets.length !== (hours === 1 ? 12 : 24)
    || !value.buckets.every(b => object(b) && number(b.start) && number(b.end) && number(b.count)
      && ['complete', 'partial', 'unknown'].includes(String(b.coverage)))
    || ![value.domains, value.sources, value.blocked_sources].every(validRank)
    || (value.catalog_revision !== undefined && !revision(value.catalog_revision))
    || ![value.device_sources, value.blocked_device_sources].every(validDeviceRank)) throw new Error('解析概览响应格式无效');
  return value;
}
