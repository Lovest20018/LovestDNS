import { suiteFetch } from './suiteApi.ts';
import type { FilterDecision } from './filterApi';

export const resolutionLabels = {
  local_hosts: '本机地址映射', local_policy: '本地规则直出',
  mosdns_cache: '内存缓存命中', mosdns_stale: '过期缓存兜底',
  unbound_raw: '本地直接递归', unbound_forward: '境外转发缓存',
  dnscrypt: '加密上游', dnscrypt_socks: '代理加密上游',
  cn_fallback: '国内并发解析', custom_forward: '自定义上游转发',
  other_upstream: '其他上游', forward_failed: '转发失败',
};
export type Route = keyof typeof resolutionLabels;
export type RouteFilter = Route | 'cn' | 'cache' | 'dnscrypt_group' | 'other' | 'unknown' | 'overseas' | 'direct' | 'attention';
export const routeFilterLabels: Record<RouteFilter, string> = {
  ...resolutionLabels, cn: '国内解析', cache: '全部内存缓存', dnscrypt_group: '全部加密上游',
  overseas: '境外与自定义转发', direct: '本地直接处理', attention: '异常与待关注',
  other: '其他与失败', unknown: '未知路径',
};
export const triggerLabels = {
  force_forward_list: '指定转发名单', auto_forward: '自动识别境外',
  overseas_fallback: '境外默认回退', global_mark: '境外域名库',
  force_dnscrypt_list: '指定加密名单', force_recurse_list: '指定递归名单',
  cn_local: '国内本地直连', cn_fallback: '国内多路并发', non_a_aaaa: '反向解析及其他类型', custom_mod: '自定义规则',
};
export type Trigger = keyof typeof triggerLabels;
export const failureReasons = {
  timeout: '上游超时', transport: '上游连接失败', rejected: '应答不符合规则',
  cancelled: '请求已取消', mixed: '多种原因', unknown: '原因未知',
};
export const failureResults = { nxdomain: '域名不存在（NXDOMAIN）', empty: '空应答（NOERROR）', missing: '未观察到应答', other: '其他应答' };
const channels = { ...resolutionLabels, multiple: '多个通道', unknown: '通道未知' };
export const responseOriginLabels = {
  upstream: '上游真实应答', policy: '本地策略生成', cache: '内存缓存命中', failure_synthesized: '转发失败兜底',
};
export const checkResultLabels = {
  private: '命中私网地址', forward: '已转自定义上游', negative: '否定或空应答', timeout: '超时提前转发', failed: '检查上游失败',
};
export const cnAAAAShadowLabels = {
  hit: '命中纯国内 A 证据（影子）', miss: '未命中纯国内 A 证据（影子）',
};
type Reason = keyof typeof failureReasons;
type Failure = { reason: Exclude<Reason, 'unknown'>; channel: keyof typeof channels; code?: number };
type Resolution = { route: Route; upstream_ms?: number; trigger?: Trigger; failure?: Failure;
  auto_check_ms?: number; prefer_ipv4_ms?: number; check_timeout?: true;
  check_result?: keyof typeof checkResultLabels; response_origin?: keyof typeof responseOriginLabels;
  cn_negative_votes?: number; raw_wait_ms?: number; cn_aaaa_shadow?: keyof typeof cnAAAAShadowLabels };

export function failureLabel(trace: Resolution) {
  const f = trace.failure;
  if (!f) return '原因未知 · 通道未知';
  const code = f.code === undefined ? '' : '（' + ({ 2: 'SERVFAIL', 3: 'NXDOMAIN', 5: 'REFUSED' }[f.code] ?? 'RCODE ' + f.code) + '）';
  return failureReasons[f.reason] + code + ' · ' + channels[f.channel];
}
interface ElapsedStats { mean_elapsed_ms?: number | null; p95_elapsed_ms?: number | null }
type PathCount = ElapsedStats & { route: Route; count: number; mean_upstream_ms: number | null };

export function isCacheRoute(route: Route) {
  return route === 'mosdns_cache' || route === 'mosdns_stale';
}

export function isLocalRoute(route: Route) {
  return route === 'local_hosts' || route === 'local_policy';
}

const noUpstream = (route: Route) => isLocalRoute(route) || isCacheRoute(route);

export function resolutionSummary(paths: PathCount[]) {
  let hits = 0, forwards = 0, failed = 0;
  for (const { route, count } of paths) {
    if (isCacheRoute(route)) hits += count;
    else if (route === 'forward_failed') failed += count;
    else if (!isLocalRoute(route)) forwards += count;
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
  oldest_retained?: number | null;
  history_trimmed?: boolean;
  snapshot?: number;
  device_revision?: string;
}
export interface QueryBucket { slow?: number; failed?: number; start: number; end: number; count: number; evaluated?: number; blocked?: number; coverage: 'complete' | 'partial' | 'unknown' }
export interface QueryRank { value: string; count: number }
export interface QueryDeviceRank extends QueryRank { device_id?: string; name?: string; binding_revision?: string }
export type RankingView = 'cn' | 'custom_forward';
export interface QuerySummary {
  instance_id: string; status: QueryRecording; start: number; end: number; snapshot: number;
  total: number; source_count: number; latency_samples: number; latency_scopes: Record<string, number>; p95_ms: number | null;
  forward_failures?: { reason: Reason; final: keyof typeof failureResults; count: number }[];
  p99_ms?: number | null; resolution_paths?: PathCount[];
  resolution_triggers?: (PathCount & { trigger: Trigger })[];
  slow_count?: number; slow_threshold_ms?: 1000;
  unknown_path?: Required<ElapsedStats> & { count: number };
  route_rankings?: Record<RankingView, { domains: QueryRank[]; sources: QueryRank[]; device_sources?: QueryDeviceRank[] }>;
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
  if (object(value) && value.failure !== undefined) {
    const f = value.failure;
    if (value.route !== 'forward_failed' || !object(f) || Object.keys(f).some(k => !['reason', 'code', 'channel'].includes(k)) || typeof f.reason !== 'string'
      || !Object.hasOwn(failureReasons, f.reason) || f.reason === 'unknown'
      || typeof f.channel !== 'string' || !Object.hasOwn(channels, f.channel)
      || ['forward_failed', 'mosdns_cache', 'mosdns_stale', 'local_hosts', 'local_policy'].includes(f.channel)
      || (f.code !== undefined && (f.reason !== 'rejected' || !number(f.code) || !Number.isInteger(f.code) || f.code > 4095))) return false;
  }
  return object(value) && routeName(value.route)
    && Object.keys(value).every(k => ['route', 'upstream_ms', 'failure', 'trigger', 'auto_check_ms', 'prefer_ipv4_ms', 'check_timeout', 'check_result', 'response_origin', 'cn_negative_votes', 'raw_wait_ms', 'cn_aaaa_shadow'].includes(k))
    && (value.auto_check_ms === undefined || duration(value.auto_check_ms))
    && (value.prefer_ipv4_ms === undefined || duration(value.prefer_ipv4_ms))
    && (value.raw_wait_ms === undefined || ['cn_fallback', 'unbound_raw', 'forward_failed'].includes(value.route) && duration(value.raw_wait_ms))
    && (value.check_timeout === undefined || value.check_timeout === true && duration(value.auto_check_ms))
    && (value.check_result === undefined || typeof value.check_result === 'string' && Object.hasOwn(checkResultLabels, value.check_result) && duration(value.auto_check_ms))
    && (value.response_origin === undefined || typeof value.response_origin === 'string' && Object.hasOwn(responseOriginLabels, value.response_origin)
      && (isCacheRoute(value.route) ? value.response_origin === 'cache'
        : isLocalRoute(value.route) ? value.response_origin === 'policy'
        : value.route === 'forward_failed' ? ['failure_synthesized', 'upstream'].includes(value.response_origin)
        : value.response_origin === 'upstream'))
    && (value.cn_negative_votes === undefined || ['cn_fallback', 'unbound_raw', 'forward_failed'].includes(value.route) && number(value.cn_negative_votes) && Number.isInteger(value.cn_negative_votes) && value.cn_negative_votes >= 1 && value.cn_negative_votes <= 16)
    && (value.cn_aaaa_shadow === undefined || typeof value.cn_aaaa_shadow === 'string' && Object.hasOwn(cnAAAAShadowLabels, value.cn_aaaa_shadow))
    && (value.trigger === undefined || !noUpstream(value.route) && typeof value.trigger === 'string' && Object.hasOwn(triggerLabels, value.trigger))
    && (noUpstream(value.route) ? value.upstream_ms === undefined : duration(value.upstream_ms));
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
    || (value.oldest_retained != null && !number(value.oldest_retained))
    || (value.history_trimmed !== undefined && typeof value.history_trimmed !== 'boolean')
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

const countValid = (n: unknown, total: number) => number(n) && Number.isSafeInteger(n) && n <= total;
function validElapsedStats(row: ElapsedStats, optional = true) {
  const { mean_elapsed_ms: mean, p95_elapsed_ms: p95 } = row;
  return (optional && mean === undefined && p95 === undefined)
    || (mean === null && p95 === null) || (number(mean) && number(p95));
}

export async function querySummary(hours: 1 | 24, signal: AbortSignal): Promise<QuerySummary> {
  const value = await suiteFetch<QuerySummary>('/api/v1/query-records/summary?hours=' + hours + '&group=devices', { signal });
  const legacy = value.slow_count === undefined && value.slow_threshold_ms === undefined && value.unknown_path === undefined;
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
    || (!legacy && (value.slow_threshold_ms !== 1000 || !countValid(value.slow_count, value.latency_samples)
      || !object(value.unknown_path) || !countValid(value.unknown_path.count, value.total)
      || !validElapsedStats(value.unknown_path, false)))
    || !(value.p99_ms == null || number(value.p99_ms))
    || (value.forward_failures !== undefined && (!Array.isArray(value.forward_failures) || value.forward_failures.length > 24
      || !value.forward_failures.every(row => object(row) && number(row.count)
        && typeof row.reason === 'string' && Object.hasOwn(failureReasons, row.reason)
        && typeof row.final === 'string' && Object.hasOwn(failureResults, row.final))))
    || (value.resolution_paths !== undefined && (!Array.isArray(value.resolution_paths)
      || value.resolution_paths.length > Object.keys(resolutionLabels).length
      || !value.resolution_paths.every(row => object(row) && routeName(row.route) && number(row.count)
        && validElapsedStats(row, legacy) && (noUpstream(row.route) ? row.mean_upstream_ms === null : duration(row.mean_upstream_ms)))))
    || (value.resolution_triggers !== undefined && (!Array.isArray(value.resolution_triggers)
      || value.resolution_triggers.length > Object.keys(resolutionLabels).length * Object.keys(triggerLabels).length
      || !value.resolution_triggers.every(row => object(row) && routeName(row.route) && typeof row.trigger === 'string'
        && validElapsedStats(row, legacy) && !noUpstream(row.route) && Object.hasOwn(triggerLabels, row.trigger) && number(row.count) && duration(row.mean_upstream_ms))))
    || (value.route_rankings !== undefined && (!object(value.route_rankings)
      || ![value.route_rankings.cn, value.route_rankings.custom_forward].every(group =>
        object(group) && validRank(group.domains) && validRank(group.sources) && validDeviceRank(group.device_sources))))
    || !Array.isArray(value.buckets) || value.buckets.length !== (hours === 1 ? 12 : 24)
    || !value.buckets.every(b => object(b) && number(b.start) && number(b.end) && number(b.count)
      && (legacy && b.slow === undefined || countValid(b.slow, b.count))
      && (legacy && b.failed === undefined || countValid(b.failed, b.count))
      && (b.evaluated === undefined || (number(b.evaluated) && b.evaluated <= b.count))
      && (b.blocked === undefined || (number(b.blocked) && b.blocked <= (b.evaluated ?? b.count)))
      && ['complete', 'partial', 'unknown'].includes(String(b.coverage)))
    || (!legacy && value.buckets.reduce((sum, b) => sum + (b.slow ?? 0), 0) !== value.slow_count)
    || ![value.domains, value.sources, value.blocked_sources].every(validRank)
    || (value.catalog_revision !== undefined && !revision(value.catalog_revision))
    || ![value.device_sources, value.blocked_device_sources].every(validDeviceRank)) throw new Error('解析概览响应格式无效');
  return value;
}
