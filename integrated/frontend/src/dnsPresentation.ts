import type { SuiteDnsResult } from './suiteApi';
import type { QueryEvent } from './queryRecords';

const responseNames = {
  NOERROR: '无错误', NXDOMAIN: '域名不存在', SERVFAIL: '解析失败', REFUSED: '拒绝查询',
  FORMERR: '请求格式错误', NOTIMP: '不支持此操作', BADVERS: '不支持此 EDNS 版本',
};
export const responseCodes = Object.keys(responseNames);
export const unobserved = '未采集到应答';

const recordNames: Record<string, string> = {
  A: 'IPv4 地址', AAAA: 'IPv6 地址', CNAME: '域名别名', TXT: '文本记录', NS: '域名服务器',
  MX: '邮件服务器', PTR: '反向解析', SRV: '服务位置', SVCB: '服务绑定', HTTPS: 'HTTPS 服务绑定',
  SOA: '权威区域信息', ANY: '任意类型',
};
export const filterTypes = [
  ['1', 'A'], ['28', 'AAAA'], ['5', 'CNAME'], ['16', 'TXT'], ['64', 'SVCB'], ['65', 'HTTPS'],
  ['2', 'NS'], ['6', 'SOA'], ['12', 'PTR'], ['15', 'MX'], ['33', 'SRV'], ['255', 'ANY'],
];

export function recordLabel(type: string) {
  if (!Object.hasOwn(recordNames, type)) return `未知记录类型（${type}）`;
  return type === 'HTTPS' ? recordNames[type] : `${recordNames[type]}（${type}）`;
}

export function responseLabel(code?: string | null, short = false) {
  if (!code) return '未知应答';
  if (code === 'no_response_observed') return unobserved;
  if (!Object.hasOwn(responseNames, code)) return `未知应答码（${code}）`;
  const text = responseNames[code as keyof typeof responseNames];
  return short ? text : `${text}（${code}）`;
}

export function elapsedLabel(ms: number | null) {
  if (ms === null || !Number.isFinite(ms) || ms < 0) return '—';
  if (ms === 0) return '0 ms';
  if (ms < .01) return '<0.01 ms';
  return ms.toFixed(ms < 1 ? 2 : 1) + ' ms';
}

export function emptyAnswer(event: Pick<QueryEvent, 'rcode' | 'resolution'>) {
  return event.rcode === 'NOERROR' && event.resolution?.route === 'local_policy' ? '策略空应答' : '无记录（空应答）';
}

type Presentation = { label: string; tone: 'neutral' | 'good' | 'warning' | 'error' };
function codeResult(code?: string | null): Presentation {
  return { label: responseLabel(code, true), tone: !code || code === 'NOERROR' ? 'neutral'
    : ['NXDOMAIN', 'NOTIMP'].includes(code) ? 'warning' : 'error' };
}

// Captured transactions lack the full RR chain. A nonempty Answer does not prove
// that the requested type was returned, and a zero address alone proves no block.
export function captureResult(event: Pick<QueryEvent, 'outcome' | 'rcode' | 'truncated' | 'answer_count' | 'filter' | 'resolution'>): Presentation {
  if (event.outcome === 'no_response_observed') return { label: unobserved, tone: 'neutral' };
  if (event.filter?.action === 'block') return { label: '本地拦截', tone: 'warning' };
  if (event.truncated) return { label: '应答不完整', tone: 'warning' };
  if (event.rcode !== 'NOERROR' || event.answer_count === null) return codeResult(event.rcode);
  return event.answer_count === 0 ? { label: emptyAnswer(event), tone: 'neutral' } : { label: '已返回记录', tone: 'good' };
}

const statuses = {
  ok: '已取得目标记录', no_records: '未取得目标记录', dns_error: 'DNS 返回错误', incomplete: '应答不完整',
  timeout: '查询超时', network_error: '网络错误', invalid_response: '应答无效',
  invalid_input: '输入无效', probe_error: '探测失败',
};

export function diagnosticResult(result: Pick<SuiteDnsResult, 'status' | 'rcode' | 'available' | 'truncated'>): Presentation {
  const { status, rcode, available, truncated } = result;
  if (status && status !== 'ok' && status !== 'dns_error' && status !== 'no_records' && Object.hasOwn(statuses, status)) {
    return { label: statuses[status], tone: status === 'incomplete' ? 'warning' : 'error' };
  }
  if (truncated) return { label: statuses.incomplete, tone: 'warning' };
  if (rcode && rcode !== 'NOERROR') return codeResult(rcode);
  if (status === 'dns_error') return { label: statuses.dns_error, tone: 'error' };
  if (status === 'no_records' || (!available && rcode === 'NOERROR')) return { label: statuses.no_records, tone: 'warning' };
  if (available) return { label: statuses.ok, tone: 'good' };
  return { label: status ? `未知状态（${status}）` : '未取得查询结果', tone: 'neutral' };
}
