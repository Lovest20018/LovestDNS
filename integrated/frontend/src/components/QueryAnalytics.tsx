import { Activity, ArrowUpRight, Clock3, Network, RefreshCw, ShieldCheck } from 'lucide-react';
import type { CSSProperties } from 'react';
import { memo, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { diagnosticHash, parseDiagnosticRoute } from '../diagnosticRoute';
import type { DiagnosticRoute } from '../diagnosticRoute';
import { failureReasons, failureResults, querySummary, resolutionLabels, resolutionSummary, routeFilterLabels, triggerLabels } from '../queryRecords';
import type { QueryDeviceRank, QuerySummary, RankingView, Route } from '../queryRecords';
import { errorText, when } from '../suiteApi';
import { cacheRates, hitRate, redisMetrics } from '../runtimePresentation';
import { useSuite, useSuiteConfig } from '../suiteContext';
import { useMediaQuery } from '../useMediaQuery';
import { navigationPosition, restoreQueryPosition, useQueryHistory } from '../queryHistory';
import { sourceAddressKey, useSourceDevices } from '../sourceDevices';
import type { SourceDevice } from '../sourceDevices';
import { analyticsViewState, blockedSignalSummary, bucketInterceptionText, bucketTooltipAlignment } from '../overviewState';
import { SourceAddress } from './SourceDevices';
import { Badge } from './ui/Badge';
import { MetricCard } from './ui/MetricCard';
import { Empty, Notice } from './SuiteUI';
import BlockedQueries from './BlockedQueries';
import './QueryAnalytics.css';

const clock = new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false });
const localTime = (seconds: number) => clock.format(seconds * 1000);
const fullTime = (seconds: number) => new Date(seconds * 1000).toLocaleString('zh-CN');

function MiniBar({ ratio }: { ratio?: number | null }) {
  return <span className="cache-meter" aria-hidden="true"><i style={{ width: (ratio ?? 0) * 100 + '%' }} /></span>;
}

export function CacheSummary({ data, retained }: { data: QuerySummary | null; retained: boolean }) {
  const { runtime, paused, runtimeStale, runtimeError, error } = useSuite();
  const redis = redisMetrics(runtime?.redis);
  const paths = data?.resolution_paths;
  const hits = paths?.length ? resolutionSummary(paths).hits : null;
  const ratio = hits !== null && data?.total ? hits / data.total : null;
  const total = redis.total == null ? '—' : redis.total >= 10000
    ? +(redis.total / 10000).toFixed(1) + ' 万' : redis.total.toLocaleString();
  return <section className="card cache-summary" aria-label="缓存效率一览">
    <header className="query-analytics-chart-heading"><h3>缓存效率一览</h3>
      <a className="analytics-log-link" href="#/system?tab=cache">缓存与快照 <ArrowUpRight size={14} aria-hidden="true" /></a>
    </header>
    <div className="cache-steps">
      <article><h4><b>1</b>内存快速缓存</h4>
        <div className="cache-value"><strong>{hits === null ? '—' : hits.toLocaleString() + ' 次'}</strong>
          {ratio !== null && <span>占查询 {hitRate(ratio)}</span>}</div>
        <MiniBar ratio={ratio} />
        <small>{!data || hits === null ? '暂无已记录的缓存路径' : (retained ? '快照' : '近') + ' ' + ((data.end - data.start) / 3600) + ' 小时 · 直接复用已有应答'}</small>
      </article>
      <article><h4><b>2</b>本地解析缓存 <small>有效命中率</small></h4>
        <div className="cache-pair">{(['recursive', 'forward'] as const).map(key => {
          const { effective, fresh, reuse } = cacheRates(runtime?.layers[key]);
          return <div key={key}><strong>{hitRate(effective)}</strong><MiniBar ratio={effective} />
            <small>{key === 'recursive' ? '国内递归' : '境外转发'}</small>
            {!!reuse && <small className="cache-breakdown">新鲜 {hitRate(fresh)} · <span>过期复用 {hitRate(reuse)}</span></small>}
          </div>;
        })}</div>
      </article>
      <article data-good={redis.ratio !== null && redis.ratio >= .9}><h4><b>3</b>持久共享缓存</h4>
        <div className="cache-value"><strong>{hitRate(redis.ratio)}</strong><span>键查询命中率</span></div>
        <MiniBar ratio={redis.ratio} />
        <small>{total}条 · {redis.evicted?.toLocaleString() ?? '—'} 淘汰</small>
      </article>
    </div>
    {runtime && (paused || runtimeStale || runtimeError || error) && <small>运行数据为旧快照 · {when(runtime.sampled_at)}</small>}
  </section>;
}

function QueryAnalytics({ instance, paused }: { instance: string; paused: boolean }) {
  const { error: connectionError } = useSuiteConfig();
  const { owners, catalogRevision, reload: reloadDevices } = useSourceDevices();
  const history = useQueryHistory<{ hours: 1 | 24; summary: QuerySummary | null; expanded: string[]; ranking?: RankingView; selected?: number; chartLeft?: number }>(
    'analytics', { hours: 1, summary: null, expanded: [] });
  const [hours, setHours] = useState(history.value.hours);
  const [refresh, setRefresh] = useState(0);
  const [data, setData] = useState(history.value.summary);
  const [retained, setRetained] = useState(!!history.value.summary);
  const [updatingWindow, setUpdatingWindow] = useState(false);
  const [selected, setSelected] = useState(history.value.selected);
  const [ranking, setRanking] = useState(history.value.ranking);
  const [expanded, setExpanded] = useState(history.value.expanded);
  const [restore] = useState(history.entry);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(!data);
  const savedRevision = data?.catalog_revision;
  const keepSnapshot = !updatingWindow && (retained || selected !== undefined) && (!savedRevision || !catalogRevision || savedRevision === catalogRevision);
  const currentCatalog = useRef(catalogRevision);
  useLayoutEffect(() => { currentCatalog.current = catalogRevision; }, [catalogRevision]);

  useEffect(() => {
    if (restore) {
      const frame = requestAnimationFrame(() => restoreQueryPosition(restore));
      return () => cancelAnimationFrame(frame);
    }
  }, [restore]);

  useEffect(() => {
    let controller: AbortController | undefined;
    let disposed = false;
    async function load() {
      // Back navigation restores the query window. Refresh the directory so an
      // external edit can invalidate that saved snapshot.
      if (keepSnapshot) { setLoading(false); reloadDevices(); return; }
      if (controller) return;
      const request = new AbortController();
      controller = request;
      setLoading(true);
      try {
        const value = await querySummary(hours, request.signal);
        if (value.instance_id !== instance) throw new Error('查询统计的实例身份已变化');
        if (!disposed) {
          setRetained(false);
          setUpdatingWindow(false);
          setSelected(undefined);
          setData(value);
          setError('');
          if (value.catalog_revision && value.catalog_revision !== currentCatalog.current) reloadDevices();
        }
      } catch (e) {
        if (!disposed) setError(errorText(e));
      } finally {
        controller = undefined;
        if (!disposed) setLoading(false);
      }
    }
    const first = window.setTimeout(() => void load(), 0);
    const timer = paused ? undefined : window.setInterval(() => {
      if (!document.hidden) void load();
    }, 30000);
    return () => {
      disposed = true;
      window.clearTimeout(first);
      window.clearInterval(timer);
      controller?.abort();
    };
  }, [hours, instance, paused, refresh, keepSnapshot, reloadDevices]);

  const result = data && data.end - data.start === hours * 3600 ? data : null;
  const fixedWindow = retained || selected !== undefined;
  const view = analyticsViewState({ result, error, connectionError, paused, fixedWindow, formatTime: when });
  const reload = () => { reloadDevices(); setUpdatingWindow(fixedWindow); setRefresh(value => value + 1); };
  const status = result?.status;
  return <section className="query-analytics" aria-label="解析概览">
    <CacheSummary data={result} retained={view.retained} />
    <header className="analytics-heading"><div><div className="analytics-heading-title"><h2>解析概览</h2>
      {view.retained ? <Badge tone={error || connectionError ? 'warning' : 'neutral'}>{fixedWindow && !error && !connectionError && !paused ? '已固定时段' : '旧快照'}</Badge>
        : status && <Badge tone={!status.enabled ? 'neutral' : status.active ? 'good' : status.phase === 'starting' ? 'accent' : 'warning'}>
          {!status.enabled ? '采集已关闭' : status.active ? '正在采集' : status.phase === 'starting' ? '采集启动中' : '采集不可用'}
        </Badge>}</div>
      {result && <small>{fullTime(result.start)} – {fullTime(result.end)}{view.retained && ` · 采样于 ${view.sampledAtText}`}</small>}</div>
      <div className="query-analytics-actions">
        <select className="form-select" aria-label="统计时间范围" value={hours}
          onChange={event => {
            const next = event.target.value === '24' ? 24 : 1;
            setRetained(false); setSelected(undefined); setUpdatingWindow(false); setData(null); setError(''); setLoading(true);
            setHours(next); history.write({ hours: next, summary: null, expanded });
          }}>
          <option value="1">最近 1 小时</option><option value="24">最近 24 小时</option>
        </select>
        <button type="button" className="btn btn-secondary btn-sm" aria-label="刷新解析概览"
          onClick={reload} disabled={loading}><RefreshCw size={14} className={loading ? 'spin' : ''} aria-hidden="true" />{fixedWindow && '查看最新'}</button>
      </div>
    </header>
    {view.kind === 'error' && <Notice tone="error">{error || connectionError} <button type="button" className="btn btn-secondary btn-sm" disabled={loading} onClick={reload}>重新读取</button></Notice>}
    {result && (error || connectionError) && <Notice tone="warning">
      {view.staleReason}，采样于 {view.sampledAtText}。{error && `（${error}）`}{' '}
      <button type="button" className="btn btn-secondary btn-sm" disabled={loading} onClick={reload}>重新读取</button>
    </Notice>}
    {result ? <div className="analytics-panels" data-stale={!!error || !!connectionError} onClick={event => {
      if (event.defaultPrevented) return;
      const position = navigationPosition(event);
      if (!position) return;
      const chartLeft = event.currentTarget.querySelector('.analytics-scroll')?.scrollLeft;
      history.write({ hours, summary: result, ranking, expanded, selected, chartLeft }, position);
    }}><AnalyticsContent data={result} ranking={ranking} setRanking={setRanking} viewKind={view.kind} historical={view.retained} sampledAtText={view.sampledAtText}
      selection={{ selected, setSelected: start => { setUpdatingWindow(false); setSelected(start); },
        initialLeft: retained ? restore?.payload.chartLeft : undefined }}
      owners={owners} matchesCatalog={!result.catalog_revision || !catalogRevision
      || result.catalog_revision === catalogRevision} expanded={expanded} toggle={title => {
      const next = expanded.includes(title) ? expanded.filter(value => value !== title) : [...expanded, title];
      setExpanded(next); history.write({ hours, summary: null, expanded: next });
    }} /></div> : view.kind === 'loading' && <div className="analytics-loading" role="status" aria-live="polite">
      <div className="analytics-loading-kpis" aria-hidden="true"><span /><span /><span /><span /></div>
      <div className="analytics-loading-chart" aria-hidden="true" />
      <p className="suite-note">正在读取解析概览…</p>
    </div>}
  </section>;
}

export default memo(QueryAnalytics);

type ChartSelection = { selected?: number; setSelected: (start?: number) => void; initialLeft?: number };

function AnalyticsContent({ data, ranking, setRanking, viewKind, historical, selection, sampledAtText, owners, matchesCatalog, expanded, toggle }: { data: QuerySummary;
  ranking?: RankingView; setRanking: (value?: RankingView) => void;
  historical: boolean; selection: ChartSelection;
  viewKind: 'loading' | 'error' | 'disabled' | 'empty' | 'ready'; sampledAtText: string;
  owners: Record<string, SourceDevice>; matchesCatalog: boolean; expanded: string[]; toggle: (title: string) => void }) {
  const base = parseDiagnosticRoute('#/diagnostics?tab=records');
  const link = (patch: Partial<DiagnosticRoute> = {}) =>
    diagnosticHash({ ...base, start: data.start, end: data.end, snapshot: data.snapshot, ...patch });
  const sourceTarget = (item: QueryDeviceRank): Partial<DiagnosticRoute> => item.device_id
    ? { deviceId: item.device_id, deviceRevision: item.binding_revision } : { source: item.value };
  const view = data.route_rankings && ranking;
  const ranks = view ? data.route_rankings![view] : data;
  const sourceRanks = (matchesCatalog && ranks.device_sources) || ranks.sources;
  const blockRanks = (matchesCatalog && data.blocked_device_sources) || data.blocked_sources;
  const hasCoverage = data.buckets.some(bucket => bucket.coverage !== 'unknown');
  const blockedSignal = blockedSignalSummary(data);
  if (viewKind === 'disabled') return <Empty title={historical ? '采样时查询记录已关闭' : '查询记录已关闭'}>开启采集后，可查看查询趋势、热门域名和拦截统计。<br /><a className="btn btn-primary" href="#/diagnostics?tab=records&manage=1">管理采集</a></Empty>;
  if (viewKind === 'empty') return <Empty title="当前时间范围内暂无已记录查询">
    统计采样于 {sampledAtText}。{!data.status.active ? '采样时入口未在采集，请检查采集状态。' : '可确认设备已接入此 DNS 或切换统计范围。'}
    {!hasCoverage && '当前时段覆盖未知。'}<br /><a className="btn btn-secondary" href="#/diagnostics?tab=records&manage=1">管理采集</a>
  </Empty>;
  return <>
    {!data.status.enabled && <Notice>{historical && '采样时'}查询记录已关闭，以下为关闭前保留的历史记录。<a href="#/diagnostics?tab=records&manage=1">管理采集</a></Notice>}
    {data.status.enabled && !data.status.active && <Notice tone="warning">采样时入口未在采集。{!hasCoverage && '当前时段覆盖未知。'}<a href="#/diagnostics?tab=records&manage=1">管理采集</a></Notice>}
    <div className="query-analytics-kpis">
      <MetricCard label="已记录查询" icon={<><Activity className="metric-symbol" aria-hidden="true" /><ArrowUpRight className="metric-arrow" aria-hidden="true" /></>} value={<a href={link()} aria-label={`已记录查询 ${data.total}，查看记录`} data-query-focus="total">{data.total.toLocaleString()}</a>}
        detail={`${Math.round((data.end - data.start) / 3600) === 24 ? '最近 24 小时' : '最近 1 小时'} · ${data.status.active && !historical ? '实时采集' : '历史快照'}`} />
      <MetricCard label="已确认拦截" icon={<><ShieldCheck className="metric-symbol" aria-hidden="true" /><ArrowUpRight className="metric-arrow" aria-hidden="true" /></>} value={<a href={link({ decision: 'block' })} aria-label="查看已确认拦截记录" data-query-focus="blocked">{blockedSignal.value}</a>}
        detail={blockedSignal.detail} />
      <MetricCard label="活跃来源 IP" icon={<Network aria-hidden="true" />} value={data.source_count.toLocaleString()}
        detail="当前窗口内唯一来源地址" />
      <MetricCard label="常规响应速度" icon={<><Clock3 className="metric-symbol" aria-hidden="true" /><ArrowUpRight className="metric-arrow" aria-hidden="true" /></>}
        value={<a href={link({ minMs: data.slow_threshold_ms ?? 1000 })} data-query-focus="slow" aria-label="查看耗时至少 1 秒的查询">
          {data.p95_ms === null ? '—' : data.p95_ms.toFixed(2) + ' ms'}</a>}
        detail={`${data.p95_ms === null ? '' : '95% 请求不超过此值 · '}${data.slow_count === undefined ? '' : data.slow_count.toLocaleString() + ' 次达 1 秒 · '}共 ${data.latency_samples.toLocaleString()} 个样本`} />
    </div>
    <details className="suite-editor-help"><summary>如何看 P95 和 P99？</summary>
      <p className="suite-note">常规响应速度取 P95。约 95% 的应答耗时不超过此值，约 99% 不超过 P99。
        {data.p99_ms != null && '本时段 P99 为 ' + data.p99_ms.toFixed(2) + ' ms。'}
        {Object.keys(data.latency_scopes).length > 1 ? '混合采集口径' : data.latency_scopes.mosdns_entry_processing ? '核心处理耗时' : data.latency_scopes.passive_entry_packet_interval ? '入口报文间隔' : ''}</p>
    </details>
    <QueryVolume key={`volume-${data.end - data.start}`} buckets={data.buckets} link={link} {...selection} />
    {(!!data.resolution_paths?.length || !!data.unknown_path?.count || !!data.blocked) && <ResolutionPaths link={link} data={data} expanded={expanded} toggle={toggle} />}
    {data.route_rankings && <div className="analytics-rank-view" role="group" aria-label="来源与热门域名排行范围">
      <span>来源与热门域名</span>
      {([undefined, 'cn', 'custom_forward'] as const).map(key =>
        <button type="button" key={key ?? 'all'} aria-pressed={view === key} onClick={() => setRanking(key)}>
          {key === 'cn' ? '国内解析' : key ? '自定义上游转发' : '全部'}
        </button>)}
    </div>}
    <div className="query-analytics-ranks">
      <Ranking title={matchesCatalog && ranks.device_sources ? '来源设备排行' : '来源 IP 排行'} items={sourceRanks}
        owners={owners} expanded={expanded} toggle={toggle} href={item => link({ ...sourceTarget(item), route: view })} />
      <Ranking title="热门域名" items={ranks.domains} expanded={expanded} toggle={toggle}
        href={item => link({ exactDomain: item.value, route: view })} />
      <Ranking title="拦截来源排行" items={blockRanks}
        owners={owners} expanded={expanded} toggle={toggle} href={item => link({ ...sourceTarget(item), decision: 'block' })} />
    </div>
    {data.device_sources && <p className="suite-note">{matchesCatalog ? '设备排行按当前 IP 绑定归并。' : '正在同步设备备注。'}</p>}
    <BlockedQueries key={`blocked-${data.end - data.start}`} windowData={data} />
  </>;
}

type PathKey = Route | 'block' | 'unknown';
const pathGroups = {
  cn: ['cn_fallback', 'unbound_raw'],
  overseas: ['custom_forward', 'unbound_forward', 'dnscrypt', 'dnscrypt_socks', 'other_upstream'],
  direct: ['local_policy', 'mosdns_cache', 'mosdns_stale', 'block', 'local_hosts'],
  attention: ['forward_failed', 'unknown'],
} satisfies Record<string, PathKey[]>;
type GroupKey = keyof typeof pathGroups;
const ms = (n: number) => (n > 0 && n < .1 ? '<0.1' : n.toFixed(1)) + ' ms';
const latencyTone = (n: number) => n < 50 ? 'good' : n < 250 ? 'normal' : n < 1000 ? 'warning' : 'error';

function ResolutionPaths({ data, link, expanded, toggle }: {
  data: QuerySummary; link: (patch?: Partial<DiagnosticRoute>) => string;
  expanded: string[]; toggle: (title: string) => void;
}) {
  const [hovered, setHovered] = useState<GroupKey>();
  const [focused, setFocused] = useState<GroupKey>();
  const { resolution_paths: paths = [], resolution_triggers: triggers = [], total, blocked,
    unknown_path: unknownStats, forward_failures: breakdown } = data;
  const { success } = resolutionSummary(paths);
  const known = paths.reduce((sum, row) => sum + row.count, 0);
  const share = (n: number) => n && n * 1000 < total ? '<0.1%' : (100 * n / Math.max(total, 1)).toFixed(1) + '%';
  const groups = (Object.keys(pathGroups) as GroupKey[]).map(key => {
    const rows = pathGroups[key].map(route => {
      const path = paths.find(row => row.route === route);
      const stats = route === 'unknown' ? unknownStats : path;
      const count = route === 'block' ? blocked : route === 'unknown'
        ? unknownStats?.count ?? Math.max(0, total - blocked - known) : path?.count ?? 0;
      return { route, count, mean: stats?.mean_elapsed_ms, p95: stats?.p95_elapsed_ms, upstream: path?.mean_upstream_ms };
    }).filter(row => row.count > 0).sort((a, b) => b.count - a.count);
    return { key, label: routeFilterLabels[key], rows, count: rows.reduce((n, row) => n + row.count, 0) };
  });
  const direct = groups.find(group => group.key === 'direct')!;
  const active = groups.filter(group => group.count > 0);
  const highlight = (key: GroupKey) => ({
    onMouseEnter: () => setHovered(key), onMouseLeave: () => setHovered(undefined),
    onFocus: () => setFocused(key), onBlur: () => setFocused(undefined),
  });
  const counts = (field: 'reason' | 'final', labels: Record<string, string>) => Object.entries(labels).map(([key, label]) => {
    const n = breakdown?.reduce((sum, row) => sum + (row[field] === key ? row.count : 0), 0);
    return n ? <span key={key}>{label} {n.toLocaleString()} 次</span> : null;
  });
  function detail({ route, count, mean, p95, upstream }: typeof groups[number]['rows'][number]) {
    const children = triggers.filter(t => t.route === route);
    return <div className="path-item" key={route}>
      <a className="path-row" data-query-focus={'path-' + route} href={link(route === 'block' ? { decision: 'block' } : { route })}
        style={{ '--share': (count * 100 / total) + '%' } as CSSProperties}>
        <span><b>{route === 'block' ? '已确认拦截' : route === 'unknown' ? '未知路径' : resolutionLabels[route]}</b>
          <small>{count.toLocaleString()} 次 · {share(count)}</small></span>
        <span className="path-latency">
          {mean != null && <span data-level={latencyTone(mean)}>均 {ms(mean)}</span>}
          {p95 != null && <span data-level={latencyTone(p95)}>95% ≤ {ms(p95)}</span>}
          {upstream != null && mean != null && mean - upstream >= 50 && <small>上游仅 {ms(upstream)}</small>}
        </span>
      </a>
      {!!children.length && <div className="path-triggers">{children.map(t =>
        <a key={t.trigger} href={link({ route: t.route, trigger: t.trigger })} data-query-focus={'path-' + route + '-' + t.trigger}>
          {triggerLabels[t.trigger]} {t.count.toLocaleString()} 次{t.mean_elapsed_ms != null && ' · ' + ms(t.mean_elapsed_ms)}
        </a>)}</div>}
      {route === 'forward_failed' && !!breakdown?.length && <div className="path-failures">
        <div>失败原因 {counts('reason', failureReasons)}</div>
        <div>最终结果 {counts('final', failureResults)}</div>
      </div>}
    </div>;
  }
  return <section className="card analytics-paths" aria-label="分流与解析分布">
    <header className="analytics-paths-heading"><h3>分流与解析分布</h3>
      {success !== null && <span data-level={success >= 99 ? 'good' : 'normal'}>转发成功率 {success.toFixed(1)}%</span>}
      <span>直出与缓存 {share(direct.count)}</span>
      <details><summary>口径说明</summary>
        <p>共 {total.toLocaleString()} 条入口记录，其中 {known.toLocaleString()} 条有路径证据。占比按全部记录计算，触发依据已计入所属路径。
          直出与缓存包含已确认拦截。未知路径不含已确认拦截。</p>
        <p>平均耗时与 P95 按已观测到的响应统计。全程平均比上游平均多至少 50 ms 时，另列上游耗时。
          转发成功率只统计有转发结果的请求，成功表示 MosDNS 采用了上游应答。转发失败后仍可能返回应答。</p>
      </details>
    </header>
    <div className="resolution-segment-bar" aria-label="分流与解析占比">
      {active.map(({ key, label, count }) => <a key={key} href={link({ route: key })} data-group={key} {...highlight(key)}
        data-query-focus={'bar-' + key} style={{ flex: count }} aria-label={label + ' ' + share(count)} title={label + ' ' + share(count)} />)}
    </div>
    <div className="resolution-legend">
      {active.map(({ key, label, count }) => <a key={key} href={link({ route: key })} data-group={key} {...highlight(key)}
        data-query-focus={'legend-' + key}><i />{label} <b>{share(count)}</b></a>)}
    </div>
    <div className="resolution-grid">
      {groups.map(({ key, label, count, rows }) => {
        const rare = rows.filter((r, i) => key !== 'attention' && i > 0 && r.count * 200 < total
          && Math.max(r.mean ?? 0, r.p95 ?? 0) < 1000);
        const open = expanded.includes(key);
        return <article key={key} className="path-group" data-group={key} data-highlight={(hovered ?? focused) === key}>
          <a className="path-heading" data-query-focus={'group-' + key} href={link({ route: key })}>
            <h4><i />{label}</h4><span>{count.toLocaleString()} 次 · {share(count)} <ArrowUpRight size={14} aria-hidden="true" /></span>
          </a>
          {!count && (key === 'attention' ? <p className="path-clear"><ShieldCheck size={16} />本时段无转发失败与未知路径</p>
            : <p className="suite-note">本时段暂无此类查询</p>)}
          {rows.filter(row => !rare.includes(row)).map(detail)}
          {!!rare.length && <><button type="button" className="path-more" aria-expanded={open}
            onClick={() => toggle(key)}>{open ? '收起' : '展开其余 ' + rare.length + ' 项'}</button>
            {open && rare.map(detail)}</>}
        </article>;
      })}
    </div>
  </section>;
}

const coverageLabel = { complete: '覆盖完整', partial: '部分覆盖', unknown: '覆盖未知' };

function bucketIssues(bucket: QuerySummary['buckets'][number]) {
  return [bucket.slow && `慢查询 ${bucket.slow} 条`, bucket.failed && `转发失败 ${bucket.failed} 条`].filter(Boolean).join(' · ');
}

function QueryVolume({ buckets, link, selected, setSelected, initialLeft }: ChartSelection & {
  buckets: QuerySummary['buckets']; link: (patch?: Partial<DiagnosticRoute>) => string;
}) {
  const [hovered, setHovered] = useState<number | null>(null);
  const [focused, setFocused] = useState<number | null>(null);
  const previewFirst = useMediaQuery('(max-width: 900px), (pointer: coarse)');
  const followLatest = useRef(initialLeft === undefined);
  const restoreLeft = useRef(initialLeft);
  const scrollRange = useRef(0);
  const scroll = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const el = scroll.current;
    if (!el) return;
    const latest = () => {
      const range = el.scrollWidth - el.clientWidth;
      // A fast refresh can commit before the browser dispatches the scroll
      // event. Check the actual position before following the newest bucket.
      if (range === scrollRange.current && range - el.scrollLeft > 24) followLatest.current = false;
      scrollRange.current = range;
      if (followLatest.current && !el.contains(document.activeElement)) el.scrollLeft = el.scrollWidth;
    };
    if (restoreLeft.current !== undefined) {
      el.scrollLeft = restoreLeft.current;
      restoreLeft.current = undefined;
    }
    latest();
    const observer = new ResizeObserver(latest);
    observer.observe(el);
    return () => observer.disconnect();
  }, [buckets]);
  const activeIndex = buckets.findIndex(bucket => bucket.start === (hovered ?? focused));
  const pinned = buckets.find(bucket => bucket.start === selected);
  const pinnedInterception = pinned && bucketInterceptionText(pinned);
  const clearSelection = () => {
    scroll.current?.querySelector<HTMLElement>('[aria-current="true"]')?.focus({ preventScroll: true });
    setSelected(undefined);
    setHovered(null);
    setFocused(null);
  };
  const current = activeIndex >= 0 ? buckets[activeIndex] : undefined;
  const currentInterception = current ? bucketInterceptionText(current) : '';
  const hasBlockedBuckets = buckets.some(bucket => (bucket.blocked ?? 0) > 0);
  const tooltipAlign = bucketTooltipAlignment(activeIndex, buckets.length);
  const peak = Math.max(0, ...buckets.map(bucket => bucket.count));
  const midpoint = Math.floor(peak / 2);
  return <section className="card query-analytics-chart-wrap" aria-label="查询量趋势"
    onKeyDown={event => { if (event.key === 'Escape') clearSelection(); }}>
    <header className="query-analytics-chart-heading"><h3>查询量趋势</h3>
      <a className="analytics-log-link" href={link()} data-query-focus="analytics-records">查询记录<ArrowUpRight size={14} aria-hidden="true" /></a>
    </header>
    <div className="analytics-plot" data-midpoint={midpoint > 0} style={{ '--midpoint-top': `${peak ? 100 * (1 - midpoint / peak) : 50}%` } as CSSProperties} onPointerLeave={() => setHovered(null)} onBlur={event => {
      if (!event.currentTarget.contains(event.relatedTarget)) setFocused(null);
    }}>
      <div className="analytics-axis" aria-hidden="true"><span>{peak || ''}</span><span>{midpoint || ''}</span><span>0</span></div>
      <div ref={scroll} className="analytics-scroll" onScroll={({ currentTarget }) => {
        // Resize can deliver a scroll event before ResizeObserver. Don't
        // interpret the previous viewport's end position as a user scroll.
        const range = currentTarget.scrollWidth - currentTarget.clientWidth;
        if (range === scrollRange.current) followLatest.current = range - currentTarget.scrollLeft <= 24;
      }}><div className="query-analytics-chart" style={{ '--bucket-count': buckets.length } as CSSProperties}>
        {buckets.map((bucket, index) => {
          const interception = bucketInterceptionText(bucket);
          const issues = bucketIssues(bucket);
          const blockedRatio = bucket.count > 0 && bucket.blocked ? Math.min(100, (100 * bucket.blocked) / bucket.count) : 0;
          const label = `${fullTime(bucket.start)} – ${fullTime(bucket.end)}，${bucket.count} 条${interception ? `，${interception}` : ''}，${coverageLabel[bucket.coverage]}${issues ? '，' + issues : ''}`;
          return <a key={bucket.start} href={link({ start: bucket.start, end: bucket.end })} aria-label={label}
            tabIndex={pinned && pinned !== bucket ? -1 : 0}
            aria-current={selected === bucket.start ? 'true' : undefined}
            onClick={event => {
              if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
              if (previewFirst || (event.nativeEvent as PointerEvent).pointerType === 'touch') {
                event.preventDefault();
                setSelected(bucket.start);
              }
            }}
            onKeyDown={event => {
              if (event.key === ' ') {
                event.preventDefault();
                setSelected(bucket.start);
                return;
              }
              const next = event.key === 'ArrowLeft' ? index - 1 : event.key === 'ArrowRight' ? index + 1
                : event.key === 'Home' ? 0 : event.key === 'End' ? buckets.length - 1 : null;
              if (next === null) return;
              event.preventDefault();
              const item = event.currentTarget.parentElement?.children[next] as HTMLElement | undefined;
              item?.focus();
              if (pinned && buckets[next]) setSelected(buckets[next].start);
            }}
            onPointerEnter={() => setHovered(bucket.start)} onFocus={event => {
              setHovered(null);
              setFocused(bucket.start);
              event.currentTarget.scrollIntoView({ block: 'nearest', inline: 'nearest' });
            }}
            data-query-focus={`bucket:${bucket.start}`} className={`query-analytics-bucket ${bucket.coverage}`}>
            <span className="query-analytics-bar" data-count={bucket.count} data-blocked={bucket.blocked ?? 0}
              style={{ height: `${peak ? 100 * bucket.count / peak : 0}%` }}>
              {blockedRatio > 0 && <span className="query-analytics-bar-blocked" style={{ height: `${blockedRatio}%` }} />}
            </span>
            {(buckets.length - 1 - index) % Math.ceil(buckets.length / 6) === 0 && <small>{localTime(bucket.start)}</small>}
          </a>;
        })}
      </div></div>
      {current && !pinned && <div className="analytics-tooltip" data-align={tooltipAlign} role="tooltip">
        <span>{fullTime(current.start)} – {fullTime(current.end)}</span>
        <strong>{current.count.toLocaleString()} 条 · {coverageLabel[current.coverage]}</strong>
        {bucketIssues(current) && <small>{bucketIssues(current)}</small>}
        {currentInterception && <small className="analytics-tooltip-filter">{currentInterception}</small>}
      </div>}
    </div>
    {pinned && <div className="analytics-selection">
      <div role="status" aria-atomic="true">
        <span>{fullTime(pinned.start)} – {fullTime(pinned.end)}</span>
        <strong>{pinned.count.toLocaleString()} 条 · {coverageLabel[pinned.coverage]}</strong>
        {bucketIssues(pinned) && <small>{bucketIssues(pinned)}</small>}
        {pinnedInterception && <small className="analytics-tooltip-filter">{pinnedInterception}</small>}
      </div>
      <a className="btn btn-primary" data-query-focus="selected-bucket" href={link({ start: pinned.start, end: pinned.end })}>查看记录</a>
      <button type="button" className="btn btn-secondary" onClick={clearSelection}>取消选择</button>
    </div>}
    <p className="query-analytics-key">{Object.entries(coverageLabel).map(([key, label]) => <span key={key}><i className={key} />{label}</span>)}
      {hasBlockedBuckets && <span><i className="blocked" />已确认拦截</span>}
      {buckets.some(bucket => bucket.coverage !== 'complete') && <span>缺口时段仅统计保留的记录</span>}
    </p>
  </section>;
}

function Ranking({ title, items, href, owners, expanded, toggle }: { title: string; items: QueryDeviceRank[]; href: (item: QueryDeviceRank) => string;
  owners?: Record<string, SourceDevice>; expanded: string[]; toggle: (title: string) => void }) {
  const open = expanded.includes(title);
  const largest = Math.max(1, ...items.map(item => item.count));
  const visible = open ? items : items.slice(0, 5);
  return <div className="card query-analytics-ranking"><h3>{title}</h3>
    {items.length ? <ul>{visible.map(item => <li key={item.value}>
      <a className="analytics-rank-link" href={href(item)} title={item.name ? `${item.name} (${item.value})` : item.value} data-query-focus={`${title}:${item.value}`}
        style={{ '--rank-width': (item.count / largest * 100) + '%' } as CSSProperties}>
        {item.device_id ? <span className="source-address source-address-name">{item.name}</span>
          : owners ? <SourceAddress ip={item.value} name={owners[sourceAddressKey(item.value)]?.name} /> : <code title={item.value}>{item.value}</code>}
        <span>{item.count.toLocaleString()}</span></a>
    </li>)}</ul> : <p className="suite-note">暂无记录</p>}
    {items.length > 5 && <button type="button" className="analytics-rank-more" aria-expanded={open}
      onClick={() => toggle(title)}>{open ? '收起排行' : `查看其余 ${items.length - 5} 项`}</button>}
  </div>;
}
