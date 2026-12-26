import { routeFilterLabels, triggerLabels, type RouteFilter, type Trigger } from './queryRecords.ts';

export type DiagnosticTab = 'records' | 'query' | 'compare';
export interface DiagnosticRoute {
  tab: DiagnosticTab;
  deviceHelp?: boolean;
  manage?: boolean;
  source: string;
  deviceId?: string;
  deviceRevision?: string;
  filterDomain: string;
  exactDomain: string;
  qtype: string;
  response: string;
  decision: string;
  minMs?: number;
  range?: 1 | 24;
  route?: RouteFilter;
  trigger?: Trigger;
  start: number | null;
  end: number | null;
  snapshot: number | null;
  before: number | null;
  automatic: boolean;
  domain: string;
  record: string;
}

function unsigned(value: string | null): number | null {
  return value !== null && /^\d+$/.test(value) && Number.isSafeInteger(Number(value)) ? Number(value) : null;
}

export function parseDiagnosticRoute(hash: string, remembered = '', canRecord = true): DiagnosticRoute {
  const search = hash.split('?')[1] ?? '';
  const params = new URLSearchParams(search || remembered.split('?')[1] || '');
  const requested = params.get('tab');
  // A shortcut to an active query should keep the user's record-filter context.
  // Explicit record-list links remain self-contained and override remembered state.
  if (search && (requested === 'query' || requested === 'compare' || (!requested && params.has('domain')))) {
    const previous = new URLSearchParams(remembered.split('?')[1] ?? '');
    const sourceSelected = params.has('source') || params.has('device_id');
    for (const key of ['source', 'device_id', 'device_revision', 'filter_domain', 'exact', 'qtype', 'response', 'decision', 'route', 'trigger',
      'start', 'end', 'snapshot', 'before', 'auto', 'minMs', 'range']) {
      if (sourceSelected && ['source', 'device_id', 'device_revision', 'before'].includes(key)) continue;
      if (!params.has(key) && previous.has(key)) params.set(key, previous.get(key)!);
    }
  }
  const tab = requested === 'device' ? 'query' : requested === 'compare' || requested === 'query' ? requested
    : requested === 'records' && canRecord ? 'records'
      : params.has('domain') || !canRecord ? 'query' : 'records';
  const cursor = params.get('before') ?? '';
  const before = /^[1-9]\d*$/.test(cursor) && Number.isSafeInteger(Number(cursor)) ? Number(cursor) : null;
  const qtype = params.get('qtype') ?? '';
  const start = unsigned(params.get('start'));
  const end = unsigned(params.get('end'));
  const window = start !== null && end !== null && end > start && end - start <= 86400 && end <= 253402300800;
  const minMs = unsigned(params.get('minMs'));
  const range = unsigned(params.get('range'));
  const response = params.get('response') ?? '';
  const decision = params.get('decision') ?? '';
  const source = canRecord ? (params.get('source') ?? '').slice(0, 45) : '';
  const deviceId = params.get('device_id') ?? '';
  const deviceRevision = params.get('device_revision') ?? '';
  const byDevice = canRecord && !source && /^[a-f0-9]{32}$/.test(deviceId);
  const binding = /^[a-f0-9]{64}$/.test(deviceRevision) ? deviceRevision : '';
  const snapshot = canRecord ? unsigned(params.get('snapshot')) : null;
  return {
    tab, ...(tab === 'query' && (requested === 'device' || params.get('help') === 'device') ? { deviceHelp: true } : {}),
    ...(tab === 'records' && params.get('manage') === '1' ? { manage: true } : {}),
    source, ...(byDevice ? { deviceId, ...(binding ? { deviceRevision: binding } : {}) } : {}),
    filterDomain: canRecord ? (params.get('filter_domain') ?? '').slice(0, 253) : '',
    exactDomain: canRecord ? (params.get('exact') ?? '').slice(0, 1021) : '',
    qtype: canRecord && /^[1-9]\d*$/.test(qtype) && Number(qtype) <= 65535 ? qtype : '',
    response: canRecord && /^(no_response_observed|[A-Z0-9_]{1,20})$/.test(response) ? response : '',
    ...(canRecord && params.get('route') && Object.hasOwn(routeFilterLabels, params.get('route')!)
      ? { route: params.get('route') as RouteFilter } : {}),
    ...(canRecord && params.get('trigger') && Object.hasOwn(triggerLabels, params.get('trigger')!)
      ? { trigger: params.get('trigger') as Trigger } : {}),
    ...(canRecord && minMs !== null && minMs <= 30000 ? { minMs } : {}),
    ...(canRecord && window && (range === 1 || range === 24) && end - start === range * 3600 ? { range } : {}),
    decision: canRecord && ['block', 'allow', 'pass'].includes(decision) ? decision : '',
    start: canRecord && window ? start : null,
    end: canRecord && window ? end : null,
    snapshot, before: canRecord && (!byDevice || (binding && snapshot !== null)) ? before : null,
    automatic: canRecord && params.get('auto') === '1',
    domain: (params.get('domain') ?? 'www.baidu.com').slice(0, 253),
    record: (params.get('record') ?? 'A').toUpperCase(),
  };
}

export function diagnosticHash(route: DiagnosticRoute): string {
  const params = new URLSearchParams({ tab: route.tab });
  if (route.tab === 'query' && route.deviceHelp) params.set('help', 'device');
  if (route.tab === 'records' && route.manage) params.set('manage', '1');
  const filters = queryRecordParams(route);
  filters.delete('limit');
  filters.delete('min_elapsed_ms');
  if (route.minMs !== undefined) params.set('minMs', String(route.minMs));
  if (route.range && route.end !== null) params.set('range', String(route.range));
  filters.delete('domain');
  filters.forEach((value, key) => params.set(key, value));
  if (route.filterDomain) params.set('filter_domain', route.filterDomain);
  if (route.automatic) params.set('auto', '1');
  if (route.domain !== 'www.baidu.com') params.set('domain', route.domain);
  if (route.record !== 'A') params.set('record', route.record);
  return `#/diagnostics?${params}`;
}

export function queryRecordParams(route: DiagnosticRoute, limit = 50): URLSearchParams {
  const params = new URLSearchParams({ limit: String(limit) });
  if (route.source) params.set('source', route.source);
  else if (route.deviceId) {
    params.set('device_id', route.deviceId);
    if (route.deviceRevision) params.set('device_revision', route.deviceRevision);
  }
  if (route.filterDomain) params.set('domain', route.filterDomain);
  if (route.exactDomain) params.set('exact', route.exactDomain);
  if (route.qtype) params.set('qtype', route.qtype);
  if (route.response) params.set('response', route.response);
  if (route.route) params.set('route', route.route);
  if (route.trigger) params.set('trigger', route.trigger);
  if (route.minMs !== undefined) params.set('min_elapsed_ms', String(route.minMs));
  if (route.decision) params.set('decision', route.decision);
  if (route.start !== null && route.end !== null) {
    params.set('start', String(route.start));
    params.set('end', String(route.end));
  }
  if (route.snapshot !== null) params.set('snapshot', String(route.snapshot));
  if (route.before !== null) params.set('before', String(route.before));
  return params;
}
