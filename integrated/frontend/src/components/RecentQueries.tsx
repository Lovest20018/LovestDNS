import { componentLabel } from '../runtimePresentation';
import { Fragment, memo, useEffect, useRef, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { useSuiteConfig } from '../suiteContext';
import { ApiError, suiteFetch, errorText, when } from '../suiteApi';
import { checkResultLabels, cnAAAAShadowLabels, failureLabel, isCacheRoute, isLocalRoute, recentQueries, recordingValid, resolutionLabels, responseOriginLabels, routeFilterLabels, triggerLabels } from '../queryRecords';
import type { QueryEvent, QueryRecords, QueryRecording } from '../queryRecords';
import { captureView, observationNote, queryAnswer, responseLabel, unobserved } from '../queryCapture';
import { diagnosticHash, queryRecordParams } from '../diagnosticRoute';
import type { DiagnosticRoute } from '../diagnosticRoute';
import { RECORD_TYPES } from '../reports';
import { captureResult, elapsedLabel, filterTypes as FILTER_TYPES, recordLabel, responseCodes as RESPONSES } from '../dnsPresentation';
import { Badge, Switch } from './ui';
import { Empty, Notice } from './SuiteUI';
import { dnsAddress } from '../dnsListeners';
import { filterLabels } from '../filterApi';
import { useFilterView } from '../filterContext';
import { navigationPosition, restoreQueryPosition, useQueryHistory } from '../queryHistory';
import { ObservationInfo } from './SourceObservations';
import { useSourceObservations } from '../useSourceObservations';
import type { Observation } from '../sourceDevices';
import { observationLabel, sourceAddressKey, useSourceDevices } from '../sourceDevices';
import { useMediaQuery } from '../useMediaQuery';
import { SourceAddress, SourceDeviceEditor } from './SourceDevices';
import './RecentQueries.css';

const PHASE = { disabled: '未开启查询记录', starting: '正在启动记录', recording: '正在记录查询', unavailable: '查询记录暂不可用' };
type Navigate = (patch: Partial<DiagnosticRoute>, replace?: boolean) => void;

const elapsedText = (event: QueryEvent) => event.elapsed_ms === null ? '—' : `${event.elapsed_ms} ms`;
function Elapsed({ event }: { event: QueryEvent }) {
  const ms = event.elapsed_ms, upstream = event.resolution?.upstream_ms;
  if (ms === null) return <>—</>;
  return <span className="query-elapsed" data-level={ms >= 1000 ? 'error' : ms >= 200 ? 'warning' : undefined}>
    {elapsedLabel(ms)}
    {upstream !== undefined && ms - upstream >= 50 && <small>上游 {elapsedLabel(upstream)}</small>}
  </span>;
}

const date = (seconds: number) => new Date(seconds * 1000).toLocaleString('zh-CN');

type Stored = { key: string; value: QueryRecords; previous?: Pick<QueryRecords, 'instance_id' | 'status'> };

function CaptureSummary({ data, previous, retained }: { data: QueryRecords; previous: Stored['previous']; retained: boolean }) {
  const { method, primary, sections, changes, reason, since, interval } = captureView(data, retained ? undefined : previous);
  const changeText = retained ? '保留上次采样，暂无对比' : reason || (changes.length
    ? changes.map(row => `${row.label} +${row.delta?.toLocaleString()}${row.unit}`).join(' · ')
    : '可对比项无新增');
  return <section className="query-capture-summary" aria-label="采集概况">
    <div className="query-capture-source">{retained && '上次采样 · '}{PHASE[data.status.phase]}
      {data.status.active && <> · {method}</>}
      {primary && <> · {primary.label}累计 {primary.total.toLocaleString()} {primary.unit}</>}
    </div>
    <div className="query-capture-change">近期变化{interval && `（两次采样相隔 ${interval}）`} · {changeText}</div>
    <details className="query-capture-details">
      <summary>采集分类详情 · 记录器本次启动以来累计</summary>
      <p className="suite-note">计数涵盖所有采集方式，不随列表筛选、停采或清空记录归零。报文采集丢弃仅涉及采集副本，与网卡接收丢包数（RX dropped）分开统计。丢弃和缺口不能换算为 DNS 失败次数。</p>
      <p className="suite-note">采样时间 {since !== undefined && <>{date(since)} 至 </>}{data.status.sampled_at > 0 ? date(data.status.sampled_at) : '未知'}。仅比较同一会话、同一采集方式下两次均上报的计数。</p>
      {sections.length === 0 && <p className="suite-note">暂无采集计数</p>}
      {sections.map(group => <section key={group.name} className="query-capture-group" data-historical={group.historical}>
        <h4>{group.name}{group.historical && ' · 仅历史累计'}</h4>
        <dl className="query-capture-metrics">{group.rows.map(row => <div key={row.key}>
          <dt>{row.label}</dt><dd>累计 {row.total.toLocaleString()}{row.unit}
            {!group.historical && (row.delta === null ? ' · 暂无对比' : ` · 新增 ${row.delta.toLocaleString()}${row.unit}`)}
          </dd>
        </div>)}</dl>
      </section>)}
      <p className="suite-note">{observationNote}</p>
    </details>
  </section>;
}

function QueryResult({ event }: { event: QueryEvent }) {
  const { tone, label } = captureResult(event);
  const blocked = event.filter?.action === 'block';
  return <>
    {event.outcome === 'no_response_observed'
      ? <span className="query-record-unobserved">{label}</span>
      : <strong title={responseLabel(event.rcode)}><Badge tone={tone}>{label}</Badge></strong>}
    {blocked && event.outcome === 'no_response_observed' && <span className="query-record-blocked">本地拦截</span>}
    {event.truncated && (blocked || event.outcome === 'no_response_observed') && <small>报文截断</small>}
    {!blocked && event.resolution && <small className="query-record-route">{event.resolution.route === 'forward_failed' ? '转发失败 · ' + failureLabel(event.resolution) : resolutionLabels[event.resolution.route]}{event.resolution.trigger && ' · ' + (triggerLabels[event.resolution.trigger] ?? '未知依据')}</small>}
  </>;
}

function RecentQueries({ route: inputRoute, navigate }: { route: DiagnosticRoute; navigate: Navigate }) {
  const { caps, paused } = useSuiteConfig();
  const compact = useMediaQuery('(max-width: 700px)');
  const { owners, groups, reload: reloadDevices } = useSourceDevices();
  const memory = useQueryHistory<{ expanded: string; snapshot?: number; deviceRevision?: string }>('queryRecords', { expanded: '' });
  const route = { ...inputRoute, snapshot: inputRoute.snapshot ?? memory.restoration?.payload.snapshot ?? null,
    deviceRevision: inputRoute.deviceRevision || (inputRoute.deviceId ? memory.restoration?.payload.deviceRevision : undefined) };
  const instanceId = caps?.instance_id ?? '';
  const observed = useSourceObservations(caps?.features.query_recording ? instanceId : '');
  const pageSize = useMediaQuery('(max-width: 640px)') ? 20 : 50;
  const params = queryRecordParams(route, pageSize).toString();
  const dataKey = `${instanceId}:${params}`;
  const [stored, setStored] = useState<Stored | null>(null);
  const data = stored?.key === dataKey ? stored.value : null;
  const hasData = !!data;
  const [error, setError] = useState('');
  const [bindingConflict, setBindingConflict] = useState(false);
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const updateBusy = (value: boolean) => { busyRef.current = value; setBusy(value); };
  const [refresh, setRefresh] = useState(0);
  const [confirmClear, setConfirmClear] = useState(false);
  const [deviceDraft, setDeviceDraft] = useState<{ dataKey: string; eventId: string; name: string } | null>(null);
  const expanded = memory.value.expanded;
  const request = useRef<AbortController | null>(null);
  const allowed = caps?.features.query_recording === true;
  const reload = () => setRefresh(value => value + 1);
  useEffect(() => {
    const restored = () => setRefresh(value => value + 1);
    window.addEventListener('lovestdns-auth-restored', restored);
    return () => window.removeEventListener('lovestdns-auth-restored', restored);
  }, []);
  useEffect(() => {
    if (!allowed) return;
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      request.current?.abort();
      request.current = controller;
      updateBusy(true);
      try {
        const result = await recentQueries(new URLSearchParams(params), controller.signal);
        if (controller.signal.aborted) return;
        if (result.instance_id !== instanceId) throw new Error('查询记录的实例身份已变化，请刷新服务信息');
        setStored(old => ({ key: dataKey, value: result, previous: old
          ? { instance_id: old.value.instance_id, status: old.value.status } : undefined }));
        setError(''); setBindingConflict(false);
      } catch (e) {
        if (!controller.signal.aborted) {
          setError(errorText(e));
          setBindingConflict(e instanceof ApiError && e.status === 409);
        }
      }
      finally { if (!controller.signal.aborted) updateBusy(false); }
    }, 0);
    return () => {
      window.clearTimeout(timer);
      request.current?.abort();
    };
  }, [allowed, params, instanceId, dataKey, refresh]);
  useEffect(() => {
    if (!route.automatic || paused || route.before !== null || route.end !== null || route.snapshot !== null) return;
    const timer = window.setInterval(() => { if (!document.hidden && !busyRef.current) setRefresh(value => value + 1); }, 5000);
    return () => window.clearInterval(timer);
  }, [route.automatic, paused, route.before, route.end, route.snapshot]);
  const change = async (clear = false) => {
    if (!data || busy) return;
    updateBusy(true); setError(''); request.current?.abort();
    const controller = new AbortController(); request.current = controller;
    try {
      const status = await suiteFetch<QueryRecording>(clear ? '/api/v1/query-records' : '/api/v1/query-recording', {
        method: clear ? 'DELETE' : 'PUT', signal: controller.signal,
        ...(clear ? {} : { body: JSON.stringify({ enabled: !data.status.enabled }) }),
      });
      if (!recordingValid(status)) throw new Error('记录状态响应格式无效');
      if (!controller.signal.aborted) {
        setStored(old => old ? { key: old.key, value: { ...old.value, status, ...(clear ? {
          events: [], next_before: null, history_changed: route.snapshot !== null, oldest_retained: null, history_trimmed: true,
        } : {}) } } : old);
        setConfirmClear(false);
        if (clear) {
          observed.reload();
          setDeviceDraft(null);
          memory.write({ expanded: '' });
          memory.dismissRestoration();
          navigate({ before: null, snapshot: route.end === null ? null : route.snapshot }, true);
        }
      }
    } catch (e) { if (!controller.signal.aborted) setError(errorText(e)); }
    finally { if (!controller.signal.aborted) updateBusy(false); }
  };
  const manage = useRef<HTMLDetailsElement>(null);
  const results = useRef<HTMLDivElement>(null);
  const showManagement = () => {
    const panel = manage.current;
    if (!panel) return;
    panel.open = true;
    const summary = panel.querySelector('summary');
    summary?.focus({ preventScroll: true });
    summary?.scrollIntoView({ block: 'center' });
  };
  useEffect(() => {
    if (!inputRoute.manage) return;
    const frame = requestAnimationFrame(showManagement);
    return () => cancelAnimationFrame(frame);
  }, [inputRoute.manage, hasData]);
  const restored = useRef<typeof memory.restoration>(null);
  useEffect(() => {
    if (!data || !memory.restoration?.focus || restored.current === memory.restoration) return;
    const item = memory.restoration;
    const frame = requestAnimationFrame(() => {
      restored.current = item;
      const missing = item.payload.expanded && !data.events.some(event => event.id === item.payload.expanded);
      restoreQueryPosition(missing ? { focus: 'records-recent' } : item);
    });
    return () => cancelAnimationFrame(frame);
  }, [data, memory.restoration]);
  if (!allowed) return null;
  const status = data?.status;
  const sourceLink = (event: QueryEvent) => <a aria-label={`筛选来源 ${event.source_ip}`}
    data-query-focus={`record-source:${event.id}`} href={diagnosticHash({ ...route, source: event.source_ip, before: null })}>
    <SourceAddress ip={event.source_ip} name={observationLabel(observed.byIp.get(sourceAddressKey(event.source_ip)),
      owners[sourceAddressKey(event.source_ip)]?.name, event.observed_at)} /></a>;
  const open = (event: QueryEvent) => expanded === event.id;
  const expandButton = (event: QueryEvent) => <button type="button" className="query-record-expand"
    data-query-focus={`record:${event.id}`} aria-expanded={open(event)}
    aria-controls={open(event) ? 'query-record-expanded' : undefined} onClick={() => toggle(event)}>{event.domain}</button>;
  const toggle = (event: QueryEvent) => {
    setDeviceDraft(null);
    memory.write({ ...memory.value, expanded: open(event) ? '' : event.id });
  };
  // Keep an open device note draft when the expanded row changes layout.
  const details = (event: QueryEvent) => <QueryDetails id="query-record-expanded" event={event} route={route} observation={observed.byIp.get(sourceAddressKey(event.source_ip))} deviceEditor={{
    draft: deviceDraft?.dataKey === dataKey && deviceDraft.eventId === event.id ? deviceDraft.name : null,
    setDraft: name => setDeviceDraft(current => name !== null ? { dataKey, eventId: event.id, name }
      : current?.dataKey === dataKey && current.eventId === event.id ? null : current),
  }} />;
  const recent = (discardWindow = false) => {
    setDeviceDraft(null);
    memory.write({ expanded: '' });
    memory.dismissRestoration();
    navigate({
      before: null,
      snapshot: discardWindow || route.end === null ? null : route.snapshot,
      ...(discardWindow ? { deviceRevision: undefined } : {}),
      ...(discardWindow ? { start: null, end: null } : {}),
    });
    if (discardWindow) results.current?.focus();
  };
  const missing = !!(data && expanded && !data.events.some(open)) || !!(data && route.before !== null && !data.events.length);
  return <section className="card suite-section query-console"><header><p>当前实例已记录的入口查询</p><div className="suite-button-row">
      <button type="button" className="btn btn-secondary btn-sm" onClick={showManagement}>管理采集</button>
      <button className="btn btn-secondary btn-sm" disabled={busy} onClick={reload}><RefreshCw size={14} />{busy ? '读取中…' : '刷新记录'}</button>
    </div></header>
    {error && <Notice tone="error">{error}{data && '；下方保留上次结果。'}</Notice>}
    {error && bindingConflict && route.deviceId && <div className="suite-button-row">
      <button type="button" className="btn btn-secondary btn-sm" onClick={() => {
        reloadDevices();
        memory.dismissRestoration();
        navigate({ before: null, deviceRevision: undefined, snapshot: route.end === null ? null : route.snapshot }, true);
      }}>按当前地址重新读取</button>
      <button type="button" className="btn btn-secondary btn-sm" onClick={() => {
        memory.dismissRestoration();
        navigate({ deviceId: undefined, deviceRevision: undefined, before: null });
      }}>清除设备筛选</button>
    </div>}
    {data?.history_trimmed && !data.history_changed && !!data.status.retained_rows && <Notice tone="warning">保留期内有记录因手动清空或达到容量上限被提前清理。
      {data.oldest_retained != null && '当前全库最早记录为 ' + when(data.oldest_retained)}</Notice>}
    {data?.history_changed && <Notice tone="warning">此统计窗口的部分记录可能已过期、清空或达到容量上限。<a href="#/">返回解析概览</a></Notice>}
    {missing && <Notice tone="warning">原查询记录可能已按保留规则清理。
      <button type="button" className="btn btn-secondary btn-sm" data-query-focus="records-recent" onClick={() => recent(true)}>返回最近记录</button>
    </Notice>}
    <div className="query-tools"><QueryFilters route={route} busy={busy} groups={groups} onApply={patch => {
      memory.dismissRestoration();
      const next = { ...route, ...patch, before: null };
      if (queryRecordParams(next, pageSize).toString() === params) reload();
      else navigate({ ...patch, before: null, snapshot: route.end === null ? null : route.snapshot });
    }} />
    <div className="query-record-toolbar">
      <label>时间范围 <select className="form-select" aria-label="查询时间范围" value={route.end === null ? 'recent' : route.range ?? 'fixed'}
        onChange={e => {
          if (e.target.value === 'recent') navigate({ start: null, end: null, range: undefined, snapshot: null, before: null, deviceRevision: undefined });
          else {
            const end = Math.ceil(Date.now() / 1000);
            const range = e.target.value === '24' ? 24 : 1;
            navigate({ start: end - range * 3600, range, end, snapshot: null, before: null, deviceRevision: undefined });
          }
        }}>
        <option value="recent">全部保留记录</option><option value="1">最近 1 小时</option><option value="24">最近 24 小时</option>
        {route.end !== null && !route.range && <option value="fixed">已选时间段</option>}
      </select></label>
      {route.start !== null && route.end !== null && <span>{date(route.start)} – {date(route.end)} · <a href="#/">解析概览</a></span>}
      {(['source', 'deviceId', 'filterDomain', 'qtype', 'response'] as const).map(key => route[key] && <button type="button" className="btn btn-secondary btn-sm" key={key}
        onClick={() => navigate({ [key]: key === 'deviceId' ? undefined : '', ...(key === 'deviceId' ? { deviceRevision: undefined } : {}), before: null })}>
        {{source: '来源', deviceId: '设备', filterDomain: '域名', qtype: '类型', response: '应答'}[key]} {key === 'deviceId' ? groups.find(group => group.device_id === route.deviceId)?.name ?? route[key]
          : key === 'response' ? responseLabel(route.response) : key === 'qtype' ? FILTER_TYPES.find(([value]) => value === route.qtype)?.[1] ?? route.qtype : route[key]} ×
      </button>)}
      {route.exactDomain && <button type="button" className="btn btn-secondary btn-sm" onClick={() => navigate({ exactDomain: '', before: null })}>精确域名 {route.exactDomain} ×</button>}
      {route.route && <button type="button" className="btn btn-secondary btn-sm" onClick={() => navigate({ route: undefined, before: null })}>路径 {routeFilterLabels[route.route]} ×</button>}
      {route.trigger && <button type="button" className="btn btn-secondary btn-sm" onClick={() => navigate({ trigger: undefined, before: null })}>依据 {triggerLabels[route.trigger]} ×</button>}
      {route.minMs !== undefined && <button type="button" className="btn btn-secondary btn-sm" onClick={() => navigate({ minMs: undefined, before: null })}>耗时 ≥{route.minMs} ms ×</button>}
      {route.decision && <button type="button" className="btn btn-secondary btn-sm" onClick={() => navigate({ decision: '', before: null })}>过滤判定 {route.decision === 'block' ? '拦截' : route.decision === 'allow' ? '放行' : '继续解析'} ×</button>}
      {route.end === null && <Switch label={`每 5 秒刷新最近页${paused ? '（已暂停）' : ''}`} checked={route.automatic} onChange={e => navigate({ automatic: e.target.checked })} />}
    </div>
    </div>
    {data && <CaptureSummary data={data} previous={stored?.previous} retained={!!error} />}
    <div ref={results} role="region" tabIndex={-1} aria-label="查询结果" aria-busy={busy} onClickCapture={event => {
      const position = navigationPosition(event);
      if (position) memory.write({ expanded, snapshot: data?.snapshot, deviceRevision: data?.device_revision },
        { ...position, focus: expanded ? `record:${expanded}` : position.focus });
    }}>
    {!data ? (!error && <Empty title="正在读取查询记录" />) : !data.events.length ? <Empty title="暂无符合条件的记录">{status?.enabled ? '确认客户端请求已到达当前入口，或调整筛选条件。' : '开启记录后，新的入口请求会显示在这里。'}</Empty>
      : !compact ? <div className="suite-table-scroll query-record-desktop">
        <table className="info-table query-record-table" aria-label="查询记录">
          <thead><tr><th scope="col">查询域名</th><th scope="col">设备来源 / 时间</th><th scope="col">应答</th><th scope="col">观测耗时</th></tr></thead>
          <tbody>{data.events.map(event => <Fragment key={event.id}>
            <tr><td>{expandButton(event)}
                <span className="query-record-card-type"><code>{event.record_type}</code> · <code>{event.transport.toUpperCase()}</code></span></td>
              <td>{sourceLink(event)}<time>{date(event.observed_at)}</time></td>
              <td><QueryResult event={event} /></td>
              <td><Elapsed event={event} /></td></tr>
            {open(event) && <tr className="query-record-detail-row"><td colSpan={4}>{details(event)}</td></tr>}
          </Fragment>)}</tbody>
        </table>
      </div> : <ul className="query-record-cards" aria-label="查询记录">{data.events.map(event => <li key={event.id} className="query-record-card">
        {expandButton(event)}
        <span className="query-record-card-type"><code>{event.record_type}</code> · <code>{event.transport.toUpperCase()}</code></span>
        <div className="query-record-card-source">{sourceLink(event)}<time>{date(event.observed_at)}</time></div>
        <dl className="query-record-card-result"><div><dt>应答</dt><dd><QueryResult event={event} /></dd></div>
          <div><dt>观测耗时</dt><dd><Elapsed event={event} /></dd></div></dl>
        {open(event) && details(event)}
      </li>)}</ul>}
    </div>
    {data && <div className="suite-button-row query-record-pages"><button className="btn btn-secondary btn-sm" disabled={busy || route.before === null && (route.end !== null || route.snapshot === null)} onClick={() => recent()}>返回最近</button><button className="btn btn-secondary btn-sm" disabled={busy || data.next_before === null} onClick={() => {
      memory.write({ expanded, snapshot: data.snapshot, deviceRevision: data.device_revision });
      navigate({ before: data.next_before, snapshot: data.snapshot ?? route.snapshot, deviceRevision: data.device_revision });
    }}>查看较早记录</button></div>}
    <details className="suite-editor-help" ref={manage}><summary>采集管理{status && ` · ${PHASE[status.phase]}`}</summary>
      {status && <><div className="query-recording-status"><div><strong>{PHASE[status.phase]}</strong><span>{status.retained_rows.toLocaleString()} 条 · 数据库 {(status.database_bytes / 1048576).toFixed(1)} MiB</span></div><div className="suite-button-row"><button className="btn btn-secondary btn-sm" disabled={busy} onClick={() => void change()}>{status.enabled ? '关闭记录' : '开启记录'}</button><button className="btn btn-danger btn-sm" disabled={busy || !status.retained_rows} onClick={() => setConfirmClear(true)}>清空记录</button></div></div>
        {!status.enabled && <Notice>开启后会保存来源 IP 和查询域名。关闭记录会保留已有记录，仍按保留期限清理。</Notice>}
        {status.phase === 'unavailable' && <Notice tone="warning">当前 DNS 入口的记录不可用。请检查 DNS 入口、采集服务及权限。</Notice>}
        {confirmClear && <Notice tone="warning"><p>清空全部查询记录、等待中的采集事件和自动观测历史？人工备注及已确认绑定会保留。</p><div className="suite-button-row"><button className="btn btn-danger btn-sm" disabled={busy} onClick={() => void change(true)}>确认清空记录</button><button className="btn btn-secondary btn-sm" disabled={busy} onClick={() => setConfirmClear(false)}>取消</button></div></Notice>}
      </>}
      <p className="suite-note">来源为 DNS 入口看到的 IP，路由器代转时可能只显示路由器。UDP 与 TCP 查询分别计数。MosDNS 事件记录核心处理时间，报文采集记录请求与应答之间的间隔。</p>
      {status && data && <p className="suite-note">最多保留 {status.limits.retention_seconds / 3600} 小时或 {status.limits.rows.toLocaleString()} 条，
        数据库上限 {status.limits.database_bytes / 1048576} MiB，总存储预算 {status.limits.storage_bytes / 1048576} MiB。
        {data.oldest_retained != null && '全库最早记录为 ' + when(data.oldest_retained) + '。'}每条最多展示 4 个 A / AAAA 地址。</p>}
    </details>
  </section>;
}

export default memo(RecentQueries);

type DeviceEditor = { draft: string | null; setDraft: (name: string | null) => void };

export function QueryDetails({ id, event, route, deviceEditor, observation }: { observation?: Observation; id?: string; event: QueryEvent; route: DiagnosticRoute; deviceEditor?: DeviceEditor }) {
  const { caps } = useSuiteConfig();
  const { apply, task, state: filter, error: filterError } = useFilterView();
  const { owners, allowed } = useSourceDevices();
  const [localDraft, setLocalDraft] = useState<string | null>(null);
  const draft = deviceEditor ? deviceEditor.draft : localDraft;
  const setDraft = deviceEditor?.setDraft ?? setLocalDraft;
  const device = owners[sourceAddressKey(event.source_ip)];
  const deviceName = device?.name;
  const verdict = event.filter;
  const trace = event.resolution;
  const blocked = verdict?.action === 'block';
  const cache = trace && isCacheRoute(trace.route);
  const path = blocked ? 'MosDNS → 本地过滤拦截' : trace ? 'MosDNS → ' + resolutionLabels[trace.route]
    : event.component === 'unbound-raw' ? 'Unbound 递归入口 · 后续路径未知' : '后续路径未知';
  const currentPolicy = !filter?.available || filterError || !filter.live_revision ? '当前活动版本未知'
    : !filter.live_enabled ? '当前过滤已关闭' : filter.live_revision === verdict?.revision ? '与当前活动版本一致' : '活动版本已变化';
  const [notice, setNotice] = useState('');
  const [error, setError] = useState(false);
  const [busy, setBusy] = useState(false);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  const allow = async (mode: 'temporary' | 'permanent') => {
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setError(false);
    setNotice('');
    try {
      const result = await apply({ action: 'allow', domain: event.domain, mode });
      if (controller.signal.aborted) return;
      if (result.job.phase === 'failed') throw new Error(result.job.message);
      const name = event.domain.toLowerCase().replace(/\.$/, '');
      const until = result.state.allow[name];
      setNotice(until === null ? '永久放行已生效' : until ? '放行已生效，到期时间 ' + date(until) : result.job.message);
    } catch (e) {
      if (!controller.signal.aborted) { setNotice(errorText(e)); setError(true); }
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  };
  return <div id={id} className="query-record-detail" role="region" aria-label={`查询详情 ${event.domain}`}>
    <h4>{event.domain}</h4>
    <div className="query-detail-verdict">
      <span>查询时判定</span>
      <strong data-action={verdict?.action}>{verdict ? filterLabels[verdict.action] : '未取得判定'}</strong>
      {verdict?.rule && <div><span>命中规则</span><code>{verdict.rule}</code>
        {verdict.source && <span title={verdict.source_id}>来自 {verdict.source}</span>}</div>}
    </div>
    <div className="query-detail-device">
      <span>{deviceName ? '设备来源 · 当前备注' : '设备来源'}</span>
      <a href={diagnosticHash({ ...route, source: event.source_ip, before: null })}>
        <SourceAddress ip={event.source_ip} name={deviceName} /></a>
      {device && <a href={diagnosticHash({ ...route, source: '', deviceId: device.device_id,
        deviceRevision: device.binding_revision, before: null })}>筛选此设备</a>}
      <span>端口 {event.source_port}</span>
      {allowed && <button type="button" className="btn btn-secondary btn-sm" aria-expanded={draft !== null}
        onClick={() => setDraft(draft === null ? deviceName ?? observation?.name?.split('.')[0] ?? '' : null)}>{deviceName ? '编辑备注' : '添加备注'}</button>}
    </div>
    {observation && <><span className="suite-note">当前地址观测 · 历史查询时的设备可能不同</span>
      <ObservationInfo item={observation} manual={deviceName} /></>}
    {draft !== null && <SourceDeviceEditor address={event.source_ip} name={deviceName} onClose={() => setDraft(null)}
      draft={{ value: draft, onChange: setDraft }} />}
    {notice && <Notice tone={error ? 'error' : undefined}>{notice}</Notice>}
    <div className="suite-button-row query-detail-actions">
    {verdict?.action === 'block' && caps?.features.dns_filter && <>
      <a className="btn btn-secondary btn-sm" href={`#/filter?tab=records&check=${encodeURIComponent(event.domain)}`}>检查当前规则</a>
      <button type="button" className="btn btn-secondary btn-sm" disabled={busy || task?.phase === 'pending'} onClick={() => void allow('temporary')}>精确放行 10 分钟</button>
      <button type="button" className="btn btn-secondary btn-sm" disabled={busy || task?.phase === 'pending'} onClick={() => void allow('permanent')}>永久放行此域名</button>
    </>}
    {RECORD_TYPES.some(type => type === event.record_type) &&
      <a className="btn btn-secondary btn-sm query-record-query"
        href={diagnosticHash({ ...route, tab: 'query', domain: event.domain, record: event.record_type })}
        aria-label={`主动查询 ${event.domain} ${event.record_type}`}>重新查询</a>}
    {verdict?.action === 'block' && caps?.features.dns_filter && <span className="suite-note">精确放行作用于整个实例。</span>}
    </div>
    <div className="query-detail-columns">
      <dl><div><dt>查询类型</dt><dd>{recordLabel(event.record_type)} · {event.transport.toUpperCase()}</dd></div>
        <div><dt>解析入口</dt><dd><code>{dnsAddress(event.entry_address, event.entry_port)}</code> · {componentLabel(event.component)}</dd></div>
        <div><dt>解析路径</dt><dd>{path} {!blocked && trace && <code>{trace.route}</code>}</dd></div>
        <div><dt>缓存状态</dt><dd>{blocked ? '拦截时未查询内存缓存' : cache
          ? trace.route === 'mosdns_stale' ? '过期缓存兜底' : '内存缓存命中'
          : trace && isLocalRoute(trace.route) ? '本地应答' : trace ? '下游缓存未知' : '未知'}</dd></div>
        {trace?.route === 'forward_failed' && <div><dt>失败原因与通道</dt><dd>{failureLabel(trace)}</dd></div>}
        {!blocked && !cache && !(trace && isLocalRoute(trace.route)) && <div><dt>分流触发依据</dt><dd>{trace?.trigger ? triggerLabels[trace.trigger] : '未知'}</dd></div>}
        {trace?.upstream_ms !== undefined && <div><dt>转发耗时</dt><dd>{trace.upstream_ms} ms <small>upstream_ms</small></dd></div>}
        {trace?.raw_wait_ms !== undefined && <div><dt>本地递归等待</dt><dd>{trace.raw_wait_ms} ms <small>raw_wait_ms</small></dd></div>}
        {trace?.response_origin && <div><dt>应答来源</dt><dd>{responseOriginLabels[trace.response_origin]}</dd></div>}
        {trace?.cn_negative_votes !== undefined && <div><dt>国内否定共识</dt><dd>{trace.cn_negative_votes} 路公共上游一致 NXDOMAIN</dd></div>}
        {trace?.auto_check_ms !== undefined && <div><dt>自动转发前检查</dt><dd>{trace.auto_check_ms} ms{trace.check_result ? ` · ${checkResultLabels[trace.check_result]}` : trace.check_timeout ? ' · 超时转发' : ''}</dd></div>}
        {trace?.prefer_ipv4_ms !== undefined && <div><dt>IPv4 优先处理</dt><dd>{trace.prefer_ipv4_ms} ms <small>包含并行解析，耗时有重叠</small></dd></div>}
        {trace?.cn_aaaa_shadow && <div><dt>国内 AAAA 影子观察</dt><dd>{cnAAAAShadowLabels[trace.cn_aaaa_shadow]}</dd></div>}
        {event.same_key_packets > 1 && <div><dt>同键请求</dt><dd>{event.same_key_packets} 次</dd></div>}
      </dl>
      <dl><div><dt>应答</dt><dd>{queryAnswer(event)}{event.truncated && " · 报文截断"}{event.outcome === 'no_response_observed' && <> · {observationNote}</>}</dd></div>
        <div><dt>应答时间</dt><dd>{event.response_at === null ? '—' : date(event.response_at)}</dd></div>
        <div><dt>响应耗时</dt><dd>{elapsedText(event)} · {event.timing_scope === 'mosdns_entry_processing' ? 'MosDNS 核心处理' : '入口报文间隔'}</dd></div>
        {verdict && <div><dt>判定版本</dt><dd>{currentPolicy}<details className="query-detail-version"><summary aria-label="查看完整判定版本"><code>{verdict.revision.slice(0, 12)}</code></summary><code>{verdict.revision}</code></details></dd></div>}
      </dl>
    </div>
  </div>;
}

function QueryFilters({ route, busy, groups, onApply }: { route: DiagnosticRoute; busy: boolean;
  groups: ReturnType<typeof useSourceDevices>['groups']; onApply: (patch: Partial<DiagnosticRoute>) => void }) {
  const [source, setSource] = useState(route.source);
  const [deviceId, setDeviceId] = useState(route.deviceId ?? '');
  const [domain, setDomain] = useState(route.filterDomain);
  const [qtype, setQtype] = useState(route.qtype);
  const [decision, setDecision] = useState(route.decision);
  const [minMs, setMinMs] = useState(route.minMs?.toString() ?? '');
  const [path, setPath] = useState(route.route);
  const [basis, setBasis] = useState(route.trigger);
  const [response, setResponse] = useState(route.response);
  const [shown, setShown] = useState(false);
  const active = [route.source, route.deviceId, route.filterDomain, route.qtype, route.response, route.exactDomain, route.minMs?.toString(), route.decision, route.route, route.trigger].filter(Boolean).length;
  const signature = JSON.stringify([route.source, route.deviceId, route.filterDomain, route.qtype, route.response, route.route, route.trigger, route.minMs, route.decision]);
  const [previous, setPrevious] = useState(signature);
  if (signature !== previous) {
    setPrevious(signature);
    setDecision(route.decision); setMinMs(route.minMs?.toString() ?? '');
    setPath(route.route); setBasis(route.trigger);
    setSource(route.source); setDeviceId(route.deviceId ?? '');
    setDomain(route.filterDomain); setQtype(route.qtype); setResponse(route.response);
  }
  const clear = () => {
    setDecision(''); setMinMs(''); setPath(undefined); setBasis(undefined);
    setSource(''); setDeviceId(''); setDomain(''); setQtype(''); setResponse('');
    onApply({ source: '', deviceId: undefined, deviceRevision: undefined, filterDomain: '', exactDomain: '', qtype: '', response: '', decision: '', minMs: undefined, route: undefined, trigger: undefined });
  };
  const shortcuts: [string, Partial<DiagnosticRoute>][] = [
    ['全部', {}], ['慢查询 ≥1s', { minMs: 1000 }], ['转发失败', { route: 'forward_failed' }],
    ['已确认拦截', { decision: 'block' }], ['未知路径', { route: 'unknown' }],
  ];
  return <>
    <div className="query-shortcuts" role="group" aria-label="排障快捷筛选">
      {shortcuts.map(([label, patch]) => <button key={label} type="button" disabled={busy}
        aria-pressed={!route.trigger && route.route === patch.route && route.minMs === patch.minMs && route.decision === (patch.decision ?? '')}
        onClick={() => onApply({ minMs: undefined, route: undefined, trigger: undefined, decision: '', ...patch })}>{label}</button>)}
    </div>
    <div className="query-filter-mobile suite-button-row">
      <button type="button" className="btn btn-secondary btn-sm" aria-expanded={shown} aria-controls="query-record-filters"
        onClick={() => setShown(!shown)}>筛选{active > 0 && `（${active} 项）`}</button>
      {active > 0 && <button type="button" className="btn btn-secondary btn-sm" disabled={busy} onClick={clear}>清除筛选</button>}
    </div>
    <form id="query-record-filters" aria-label="查询记录筛选" className="query-record-filters" data-mobile-open={shown}
      onSubmit={e => {
        e.preventDefault();
        onApply({ source: source.trim(), deviceId: deviceId || undefined,
          deviceRevision: deviceId && deviceId === route.deviceId ? route.deviceRevision : undefined,
          filterDomain: domain.trim(), qtype, response, route: path, trigger: basis, decision,
          minMs: minMs === '' ? undefined : Number(minMs) });
      }}>
    {(groups.length > 0 || deviceId) && <label>设备<select className="form-select" aria-label="筛选来源设备" value={deviceId}
      onChange={e => { setDeviceId(e.target.value); if (e.target.value) setSource(''); }}>
      <option value="">全部设备</option>
      {deviceId && !groups.some(device => device.device_id === deviceId) && <option value={deviceId}>所选设备</option>}
      {groups.map(device => <option key={device.device_id} value={device.device_id}>{device.name}
        {device.addresses[0] ? ' · ' + device.addresses[0] : ''}</option>)}
    </select></label>}
    <label>域名包含<input className="form-input" maxLength={253} aria-label="筛选查询域名" value={domain} onChange={e => setDomain(e.target.value)} placeholder="example.com" /></label>
    <label>分流路径<select className="form-select" aria-label="筛选解析路径" value={path ?? ''}
      onChange={e => setPath((e.target.value || undefined) as DiagnosticRoute['route'])}>
      <option value="">全部路径</option>{Object.entries(routeFilterLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
    </select></label>
    <label>最低耗时（ms）<input className="form-input" type="number" min="0" max="30000" step="1" inputMode="numeric"
      placeholder="不限" value={minMs} onChange={e => setMinMs(e.target.value)} /></label>
    <label>过滤判定<select className="form-select" value={decision} onChange={e => setDecision(e.target.value)}>
      <option value="">全部</option><option value="block">拦截</option><option value="allow">放行</option><option value="pass">继续解析</option>
    </select></label>
    <details className="query-secondary"><summary>更多筛选{(route.source || route.qtype || route.response || route.trigger) && ' · 已应用'}</summary>
      <div>
        <label>来源 IP<input className="form-input" aria-label="筛选来源 IP" maxLength={45} value={source}
          onChange={e => { setSource(e.target.value); if (e.target.value) setDeviceId(''); }} placeholder="完整 IPv4 / IPv6" /></label>
        <label>类型<select className="form-select" aria-label="筛选查询类型" value={qtype} onChange={e => setQtype(e.target.value)}><option value="">全部</option>{FILTER_TYPES.map(([value, label]) => <option key={value} value={value}>{recordLabel(label)}</option>)}{qtype && !FILTER_TYPES.some(([value]) => value === qtype) && <option value={qtype}>类型 {qtype}</option>}</select></label>
        <label>响应<select className="form-select" aria-label="筛选响应" value={response} onChange={e => setResponse(e.target.value)}><option value="">全部</option>
          <optgroup label="DNS 应答码">
            {RESPONSES.map(value => <option key={value} value={value}>{responseLabel(value)}</option>)}
            {response && response !== 'no_response_observed' && !RESPONSES.includes(response) && <option value={response}>{responseLabel(response)}</option>}
          </optgroup>
          <optgroup label="采集结果"><option value="no_response_observed">{unobserved}</option></optgroup>
        </select></label>
        <label>触发依据<select className="form-select" aria-label="筛选分流触发依据" value={basis ?? ''}
          onChange={e => setBasis((e.target.value || undefined) as DiagnosticRoute['trigger'])}>
          <option value="">全部依据</option>{Object.entries(triggerLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select></label>
      </div>
    </details>
    <div className="suite-button-row"><button className="btn btn-secondary" disabled={busy}>筛选</button>
      <button type="button" className="btn btn-secondary" disabled={busy} onClick={clear}>清除筛选</button>
    </div>
  </form></>;
}
