import { ApiError, suiteFetch } from './suiteApi.ts';

export interface FilterDecision {
  action: 'block' | 'allow' | 'pass';
  revision: string;
  id?: string;
  source?: string;
  source_id?: string;
  rule?: string;
  until?: number;
}
interface RuleCounts { valid: number; duplicates: number; ignored: number; unsupported: number; invalid: number; protected: number; scopes?: Record<string, number> }
export type FilterSourceType = 'block' | 'allow';
export interface FilterSource {
  id: string; name: string; host: string; enabled: boolean; interval: number; updated: number; parse: RuleCounts;
  type?: FilterSourceType;
}
export const blockModes = ['zero_ip', 'nxdomain', 'refused'] as const;
export const maxBlockTtl = 86400;
export interface FilterSettings {
  enabled: boolean; local_rules: string; block_mode: typeof blockModes[number]; block_ttl: number;
}
export interface FilterState extends FilterSettings {
  sources: FilterSource[]; allow: Record<string, number | null>; rules: number;
  revision: string; mode: 'mosdns' | 'recursive' | 'unavailable'; available: boolean; live_revision: string | null; live_enabled: boolean;
  draft: { id: string; source_id?: string; type?: FilterSourceType; name: string; host: string; parse: RuleCounts & { issues: {
    line: number; rule: string; kind: string; reason: string; truncated: boolean;
  }[] } } | null;
  jobs: { id: string; phase: 'pending' | 'succeeded' | 'failed'; message: string; action: string }[];
}
export type FilterAction =
  | ({ action: 'configure' } & FilterSettings)
  | { action: 'preview'; name: string; url: string; interval: number; type?: FilterSourceType }
  | { action: 'apply_preview'; preview: string; partial: boolean }
  | { action: 'refresh'; id: string }
  | { action: 'subscription'; id: string; enabled: boolean; interval: number; remove: boolean }
  | { action: 'allow'; domain: string; mode: 'temporary' | 'permanent' | 'remove' };
export type FilterCheck = Omit<FilterDecision, 'action'> & { action: FilterDecision['action'] | 'disabled'; domain: string };

export const filterLabels = { block: '拦截', allow: '放行', pass: '继续解析', disabled: '过滤已关闭' };

export function retainSourceDrafts<T>(previous: Map<string, T>, state: Pick<FilterState, 'available' | 'sources'>) {
  if (!state.available || !previous.size) return previous;
  const ids = new Set(state.sources.map(source => source.id));
  if ([...previous.keys()].every(id => ids.has(id))) return previous;
  return new Map([...previous].filter(([id]) => ids.has(id)));
}

const object = (value: unknown): value is Record<string, unknown> =>
  !!value && typeof value === 'object' && !Array.isArray(value);
const number = (value: unknown) => typeof value === 'number' && Number.isFinite(value) && value >= 0;
const strings = (value: unknown, keys: string[]) => object(value) && keys.every(key => typeof value[key] === 'string');
const sourceType = (type: unknown) => type === undefined || type === 'block' || type === 'allow';
const ruleCounts = (value: unknown) => object(value)
  && ['valid', 'duplicates', 'ignored', 'unsupported', 'invalid', 'protected'].every(key => number(value[key]))
  && (value.scopes === undefined || object(value.scopes) && Object.values(value.scopes).every(number));

function draftValid(value: unknown) {
  return value === null || object(value) && strings(value, ['id', 'name', 'host'])
    && (value.source_id === undefined || typeof value.source_id === 'string') && sourceType(value.type)
    && object(value.parse) && ruleCounts(value.parse)
    && Array.isArray(value.parse.issues) && value.parse.issues.every(issue => object(issue) && number(issue.line)
      && strings(issue, ['rule', 'kind', 'reason']) && typeof issue.truncated === 'boolean');
}

function invalidPayload() {
  return new ApiError('过滤响应格式无效，请核对服务版本', 200, '', 'INVALID_RESPONSE');
}

export async function filterState(signal?: AbortSignal) {
  const value = await suiteFetch<FilterState>('/api/v1/dns-filter', { signal });
  if (!strings(value, ['local_rules', 'revision']) || !number(value.rules)
    || !blockModes.includes(value.block_mode) || !Number.isInteger(value.block_ttl)
    || value.block_ttl < 0 || value.block_ttl > maxBlockTtl
    || !['mosdns', 'recursive', 'unavailable'].includes(value.mode)
    || (value.live_revision !== null && typeof value.live_revision !== 'string')
    || ![value.enabled, value.available, value.live_enabled].every(flag => typeof flag === 'boolean')
    || !object(value.allow) || !Object.values(value.allow).every(until => until === null || number(until))
    || !Array.isArray(value.sources) || !value.sources.every(source => object(source)
      && strings(source, ['id', 'name', 'host']) && [source.interval, source.updated].every(number)
      && typeof source.enabled === 'boolean' && sourceType(source.type) && ruleCounts(source.parse))
    || !draftValid(value.draft) || !Array.isArray(value.jobs) || !value.jobs.every(job => object(job)
      && strings(job, ['id', 'message', 'action']) && ['pending', 'succeeded', 'failed'].includes(job.phase))) {
    throw invalidPayload();
  }
  return value;
}

export async function checkFilter(domain: string, signal?: AbortSignal) {
  const value = await suiteFetch<FilterCheck>('/api/v1/dns-filter/check?' + new URLSearchParams({ domain }), { signal });
  if (!strings(value, ['domain', 'revision']) || !Object.hasOwn(filterLabels, value.action)
    || (value.action === 'block' || value.action === 'allow') && !strings(value, ['rule', 'source'])
    || (value.until !== undefined && !number(value.until))) throw invalidPayload();
  return value;
}

export function filterPreviewHref(draft: NonNullable<FilterState['draft']>, tab = 'rules') {
  return '#/filter?' + new URLSearchParams({ tab, preview: draft.id });
}

export async function submitFilter(action: FilterAction, revision: string, signal: AbortSignal) {
  const value = await suiteFetch<{ id: string }>('/api/v1/dns-filter/actions', {
    method: 'POST', signal, body: JSON.stringify({ ...action, revision }),
  });
  if (typeof value.id !== 'string' || !value.id) throw invalidPayload();
  return value;
}

function waitForPoll(ms: number, signal: AbortSignal) {
  signal.throwIfAborted();
  return new Promise<void>((resolve, reject) => {
    const timer = window.setTimeout(() => {
      signal.removeEventListener('abort', abort);
      resolve();
    }, ms);
    function abort() {
      window.clearTimeout(timer);
      reject(signal.reason);
    }
    signal.addEventListener('abort', abort, { once: true });
  });
}

export async function readFilterTask(id: string, signal: AbortSignal, publish: (state: FilterState) => void) {
  while (true) {
    signal.throwIfAborted();
    let state: FilterState;
    try {
      state = await filterState(signal);
    } catch (e) {
      signal.throwIfAborted();
      if (!(e instanceof TypeError || e instanceof ApiError && e.retryable)) throw e;
      await waitForPoll(3000, signal);
      continue;
    }
    signal.throwIfAborted();
    publish(state);
    const job = state.jobs.find(item => item.id === id);
    if (!job) throw new Error('过滤任务状态已失效，请刷新活动版本');
    if (job.phase !== 'pending') return { state, job };
    await waitForPoll(750, signal);
  }
}
