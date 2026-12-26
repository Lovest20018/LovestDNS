import type { QueryEvent, QueryRecording } from './queryRecords.ts';

import { emptyAnswer, responseLabel, unobserved } from './dnsPresentation.ts';
export { responseLabel, unobserved };
export const observationNote = '采集记录中没有应答，不能据此判定 DNS 解析失败。';

export function queryAnswer(event: Pick<QueryEvent, 'outcome' | 'rcode' | 'answer_count' | 'addresses' | 'addresses_complete' | 'filter' | 'resolution'>) {
  if (event.outcome === 'no_response_observed') return unobserved;
  const addresses = event.addresses.length ? event.addresses.join(' · ') + (event.addresses_complete ? '' : '（部分）')
    : event.answer_count === 0 ? emptyAnswer(event) : event.answer_count == null || !event.addresses_complete ? '记录信息不完整' : `已返回 ${event.answer_count} 条记录，无可展示的 IP 地址`;
  const prefix = event.filter?.action === 'block' ? '本地拦截应答 · ' : '';
  return `${prefix}${responseLabel(event.rcode)} · ${addresses}`;
}

const packets = 'linux_passive_entry_packets';
const core = 'mosdns_entry_events';
type Status = QueryRecording & { session_id?: unknown };
type Sample = { instance_id: string; status: Status };
type Group = {
  name: string;
  source?: Status['source'];
  metrics: Record<string, [label: string, unit: string]>;
};

const groups: Group[] = [
  { name: '查询事务', metrics: {
    queries_observed: ['入口事务', '笔'], stored_events: ['已保存记录', '条'],
  } },
  { name: '核心事件', source: core, metrics: {
    core_event_drops: ['核心事件丢弃', '条'],
  } },
  { name: '入口报文', source: packets, metrics: {
    kernel_drops: ['报文采集丢弃', '个报文'], unparsed_packets: ['未解析报文', '个报文'],
    tcp_untracked_packets: ['未跟踪 TCP 报文', '个报文'], tcp_retransmitted_packets: ['TCP 重传', '个报文'],
  } },
  { name: '请求与应答关联', source: packets, metrics: {
    pending_evictions: ['待应答容量丢弃', '笔'], discarded_pending: ['关联重置丢弃', '笔'],
    unmatched_responses: ['未配对应答', '次'], no_response_observed: [unobserved, '笔'],
    same_key_queries: ['同键请求', '次'], invalid_timing: ['无效计时', '次'], clock_resets: ['时钟跳变重置', '次'],
  } },
  { name: 'TCP 跟踪', source: packets, metrics: {
    tcp_gaps: ['TCP 缺口', '次'], stream_evictions: ['TCP 容量丢弃', '次'],
    tcp_idle_expirations: ['TCP 跟踪到期', '次'],
  } },
  { name: '队列与存储', metrics: {
    queue_drops: ['队列丢弃', '条'], storage_drops: ['保存丢弃', '条'],
    discarded_events: ['启停或清空丢弃', '条'], storage_errors: ['存储错误', '次'],
  } },
  { name: '采集运行', metrics: {
    capture_errors: ['采集错误', '次'],
  } },
];

function activeSource(status: Status) {
  if (!status.enabled || !status.active || status.phase !== 'recording') return;
  if (status.source === core || status.source === packets) return status.source;
}

// Recorder counters live for the process lifetime, across source switches, clears and stops.
function comparison(current: Sample, previous?: Sample) {
  const { status } = current;
  const source = activeSource(status);
  if (!source) return '暂无有效采集来源';
  if (typeof status.session_id !== 'string' || !status.session_id.trim()) return '未取得采集会话';
  if (!previous || previous.instance_id !== current.instance_id || !activeSource(previous.status)) return '首次采样，等待下一次刷新';
  const last = previous.status;
  if (status.session_id !== last.session_id) return '采集会话已变化，重新采样';
  if (source !== last.source) return '采集方式已切换，重新采样';
  if (!(status.sampled_at > last.sampled_at && last.sampled_at > 0)) return '等待新的采样时间';
  if (Object.entries(last.counters).some(([key, value]) => status.counters[key] < value)) return '采集计数已重置，重新采样';
  return last.counters;
}

export function captureView(current: Sample, previous?: Sample) {
  const { status } = current;
  const source = activeSource(status);
  const method = source === core ? 'MosDNS 核心事件' : source === packets ? '入口报文采集'
    : !status.enabled || status.phase === 'disabled' ? '已停采' : status.phase === 'starting' ? '启动中'
      : status.phase === 'unavailable' ? '暂不可用' : '未确认';
  const baseline = comparison(current, previous);
  const sections = groups.map(group => {
    const historical = !source || Boolean(group.source && group.source !== source);
    const rows = Object.entries(group.metrics).flatMap(([key, [label, unit]]) => {
      const total = status.counters[key];
      if (!Number.isSafeInteger(total)) return [];
      const before = !historical && typeof baseline !== 'string' ? baseline[key] : undefined;
      const delta = before !== undefined && Number.isSafeInteger(before) ? total - before : null;
      return [{ key, label, unit, total, delta }];
    });
    return { name: group.name, historical, rows };
  }).filter(group => group.rows.length);
  const currentRows = sections.filter(group => !group.historical).flatMap(group => group.rows);
  const primaryKey = source === core ? 'core_event_drops' : 'kernel_drops';
  const primary = currentRows.find(row => row.key === primaryKey);
  const changes = currentRows.filter(row => row.delta !== null && row.delta > 0);
  const reason = typeof baseline === 'string' ? baseline
    : !currentRows.some(row => row.delta !== null) ? '暂无可对比计数' : '';
  const since = reason ? undefined : previous?.status.sampled_at;
  const interval = since === undefined ? '' : (status.sampled_at - since < 1 ? '不足 1 秒'
    : Math.round(status.sampled_at - since).toLocaleString() + ' 秒');
  return { method, sections, primary, changes, reason, since, interval };
}
