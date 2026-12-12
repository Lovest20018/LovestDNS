import { Activity, ArrowUpRight, Clock3, Network, RefreshCw, ShieldCheck } from 'lucide-react';
import type { CSSProperties } from 'react';
import { memo, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { diagnosticHash, parseDiagnosticRoute } from '../diagnosticRoute';
import type { DiagnosticRoute } from '../diagnosticRoute';
import { querySummary, resolutionLabels, resolutionSummary } from '../queryRecords';
import type { QueryDeviceRank, QuerySummary } from '../queryRecords';
import { errorText } from '../suiteApi';
import { navigationPosition, restoreQueryPosition, useQueryHistory } from '../queryHistory';
import { sourceAddressKey, useSourceDevices } from '../sourceDevices';
import type { SourceDevice } from '../sourceDevices';
import { SourceAddress } from './SourceDevices';
import { MetricCard } from './ui/MetricCard';
import { Empty, Notice } from './SuiteUI';
import BlockedQueries from './BlockedQueries';
import './QueryAnalytics.css';

const clock = new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false });
const localTime = (seconds: number) => clock.format(seconds * 1000);
const fullTime = (seconds: number) => new Date(seconds * 1000).toLocaleString('zh-CN');

function QueryAnalytics({ instance, paused }: { instance: string; paused: boolean }) {
  const { owners, catalogRevision, reload: reloadDevices } = useSourceDevices();
  const history = useQueryHistory<{ hours: 1 | 24; summary: QuerySummary | null; expanded: string[] }>(
    'analytics', { hours: 1, summary: null, expanded: [] });
  const [hours, setHours] = useState(history.value.hours);
  const [refresh, setRefresh] = useState(0);
  const [data, setData] = useState(history.value.summary);
  const [retained, setRetained] = useState(!!history.value.summary);
  const [expanded, setExpanded] = useState(history.value.expanded);
  const [restore] = useState(history.entry);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(!data);
  const [savedRevision] = useState(history.value.summary?.catalog_revision);
  const keepSnapshot = retained && (!savedRevision || !catalogRevision || savedRevision === catalogRevision);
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
      if (keepSnapshot) { reloadDevices(); return; }
      if (controller) return;
      const request = new AbortController();
      controller = request;
      setLoading(true);
      try {
        const value = await querySummary(hours, request.signal);
        if (value.instance_id !== instance) throw new Error('查询统计的实例身份已变化');
        if (!disposed) {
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
  return <section className="query-analytics" aria-label="解析概览">
    <header className="analytics-heading"><div><h2>解析概览</h2>
      {result && <small>{fullTime(result.start)} – {fullTime(result.end)}</small>}</div>
      <div className="query-analytics-actions">
        <select className="form-select" aria-label="统计时间范围" value={hours}
          onChange={event => {
            const next = event.target.value === '24' ? 24 : 1;
            setRetained(false); setHours(next); history.write({ hours: next, summary: null, expanded });
          }}>
          <option value="1">最近 1 小时</option><option value="24">最近 24 小时</option>
        </select>
        <button type="button" className="btn btn-secondary btn-sm" aria-label="刷新解析概览"
          onClick={() => { reloadDevices(); setRetained(false); setRefresh(value => value + 1); }} disabled={loading}><RefreshCw size={14} /></button>
      </div>
    </header>
    {error && <Notice tone="error">{error}</Notice>}
    {result ? <div className="analytics-panels" onClickCapture={event => {
      const position = navigationPosition(event);
      if (position) history.write({ hours, summary: result, expanded }, position);
    }}><AnalyticsContent data={result} owners={owners} matchesCatalog={!result.catalog_revision || !catalogRevision
      || result.catalog_revision === catalogRevision} expanded={expanded} toggle={title => {
      const next = expanded.includes(title) ? expanded.filter(value => value !== title) : [...expanded, title];
      setExpanded(next); history.write({ hours, summary: null, expanded: next });
    }} /></div> : !error && <Empty title="正在读取解析概览" />}
  </section>;
}

export default memo(QueryAnalytics);

function AnalyticsContent({ data, owners, matchesCatalog, expanded, toggle }: { data: QuerySummary;
  owners: Record<string, SourceDevice>; matchesCatalog: boolean; expanded: string[]; toggle: (title: string) => void }) {
  const base = parseDiagnosticRoute('#/diagnostics?tab=records');
  const link = (patch: Partial<DiagnosticRoute> = {}) =>
    diagnosticHash({ ...base, start: data.start, end: data.end, snapshot: data.snapshot, ...patch });
  const sourceTarget = (item: QueryDeviceRank): Partial<DiagnosticRoute> => item.device_id
    ? { deviceId: item.device_id, deviceRevision: item.binding_revision } : { source: item.value };
  const sourceRanks = (matchesCatalog && data.device_sources) || data.sources;
  const blockRanks = (matchesCatalog && data.blocked_device_sources) || data.blocked_sources;
  const hasCoverage = data.buckets.some(bucket => bucket.coverage !== 'unknown');
  if (!data.status.enabled && !data.total) return <Empty title="查询记录已关闭">开启采集后，可查看查询趋势、热门域名和拦截统计。<br /><a className="btn btn-primary" href="#/diagnostics?tab=records&manage=1">管理采集</a></Empty>;
  return <>
    {!data.status.enabled && <Notice>查询记录已关闭。<a href="#/diagnostics?tab=records&manage=1">管理采集</a></Notice>}
    {data.status.enabled && !data.status.active && <Notice>正在等待入口采集恢复。{!hasCoverage && '当前时段覆盖未知。'}</Notice>}
    <div className="query-analytics-kpis">
      <MetricCard label="已记录查询" icon={<><Activity className="metric-symbol" /><ArrowUpRight className="metric-arrow" /></>} value={<a href={link()} aria-label={`已记录查询 ${data.total}，查看记录`} data-query-focus="total">{data.total.toLocaleString()}</a>} />
      <MetricCard label="已确认拦截" icon={<><ShieldCheck className="metric-symbol" /><ArrowUpRight className="metric-arrow" /></>} value={<a href={link({ decision: 'block' })} aria-label="查看已确认拦截记录" data-query-focus="blocked">{data.evaluated ? data.blocked.toLocaleString() : '—'}</a>}
        detail={data.evaluated ? `占已判定 ${(100 * data.blocked / data.evaluated).toFixed(1)}% · ${data.evaluated.toLocaleString()} 条有过滤判定 · ${(data.total - data.evaluated).toLocaleString()} 条无判定` : '尚无过滤判定样本'} />
      <MetricCard label="活跃来源 IP" icon={<Network />} value={data.source_count.toLocaleString()} />
      <MetricCard label="P95 响应耗时" icon={<Clock3 />} value={data.p95_ms === null ? '—' : data.p95_ms.toFixed(2) + ' ms'}
        detail={`${data.p99_ms == null ? '' : 'P99 ' + data.p99_ms.toFixed(2) + ' ms · '}${data.latency_samples.toLocaleString()} 个响应样本${Object.keys(data.latency_scopes).length > 1 ? ' · 混合采集口径'
          : data.latency_scopes.mosdns_entry_processing ? ' · 核心处理' : data.latency_scopes.passive_entry_packet_interval ? ' · 入口报文间隔' : ''}`} />
    </div>
    <QueryVolume key={`volume-${data.end - data.start}`} buckets={data.buckets} link={link} />
    {!!data.resolution_paths?.length && <ResolutionPaths paths={data.resolution_paths} total={data.total} />}
    <div className="query-analytics-ranks">
      <Ranking title={matchesCatalog && data.device_sources ? '来源设备排行' : '来源 IP 排行'} items={sourceRanks}
        owners={owners} expanded={expanded} toggle={toggle} href={item => link(sourceTarget(item))} />
      <Ranking title="热门域名" items={data.domains} expanded={expanded} toggle={toggle} href={item => link({ exactDomain: item.value })} />
      <Ranking title="拦截来源排行" items={blockRanks}
        owners={owners} expanded={expanded} toggle={toggle} href={item => link({ ...sourceTarget(item), decision: 'block' })} />
    </div>
    {data.device_sources && <p className="suite-note">{matchesCatalog ? '设备排行按当前 IP 绑定归并。' : '正在同步设备备注。'}</p>}
    <BlockedQueries key={`blocked-${data.end - data.start}`} windowData={data} />
  </>;
}

function ResolutionPaths({ paths, total }: { paths: NonNullable<QuerySummary['resolution_paths']>; total: number }) {
  const { hits, forwards, failed, success } = resolutionSummary(paths);
  return <details className="analytics-paths">
    <summary>解析路径 · MosDNS 缓存命中 {hits.toLocaleString()} 次
      {success !== null && <> · 转发成功率 {success.toFixed(1)}%</>}
      {failed > 0 && <strong> · 失败 {failed.toLocaleString()} 次</strong>}</summary>
    <div className="suite-table-scroll"><table className="info-table">
      <thead><tr><th>路径或结果</th><th>记录数</th><th>平均转发耗时</th></tr></thead>
      <tbody>{paths.map(row => <tr key={row.route}><td>{resolutionLabels[row.route]}</td>
        <td>{row.count.toLocaleString()}</td><td>{row.mean_upstream_ms === null ? '—' : row.mean_upstream_ms.toFixed(2) + ' ms'}</td></tr>)}</tbody>
    </table></div>
    <p className="suite-note">共 {total.toLocaleString()} 条入口记录，其中 {(hits + forwards + failed).toLocaleString()} 条有路径证据。
      转发成功率只统计有转发结果的请求，成功表示 MosDNS 采用了上游应答。下游缓存状态未知。</p>
  </details>;
}

const coverageLabel = { complete: '覆盖完整', partial: '部分覆盖', unknown: '覆盖未知' };

function QueryVolume({ buckets, link }: {
  buckets: QuerySummary['buckets']; link: (patch?: Partial<DiagnosticRoute>) => string;
}) {
  const [hovered, setHovered] = useState<number | null>(null);
  const [focused, setFocused] = useState<number | null>(null);
  const followLatest = useRef(true);
  const scrollRange = useRef(0);
  const scroll = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const el = scroll.current;
    if (!el) return;
    const latest = () => {
      scrollRange.current = el.scrollWidth - el.clientWidth;
      if (followLatest.current && !el.contains(document.activeElement)) el.scrollLeft = el.scrollWidth;
    };
    latest();
    const observer = new ResizeObserver(latest);
    observer.observe(el);
    return () => observer.disconnect();
  }, [buckets]);
  const current = buckets.find(bucket => bucket.start === (hovered ?? focused));
  const peak = Math.max(0, ...buckets.map(bucket => bucket.count));
  const midpoint = Math.floor(peak / 2);
  return <section className="card query-analytics-chart-wrap" aria-label="查询量趋势">
    <header className="query-analytics-chart-heading"><h3>查询量趋势</h3>
      <a className="analytics-log-link" href={link()} data-query-focus="analytics-records">查询记录<ArrowUpRight size={14} /></a>
    </header>
    <div className="analytics-plot" data-midpoint={midpoint > 0} style={{ '--midpoint-top': `${peak ? 100 * (1 - midpoint / peak) : 50}%` } as CSSProperties} onPointerLeave={() => setHovered(null)} onBlur={event => {
      if (!event.currentTarget.contains(event.relatedTarget)) setFocused(null);
    }} onKeyDown={event => { if (event.key === 'Escape') { setHovered(null); setFocused(null); } }}>
      <div className="analytics-axis" aria-hidden="true"><span>{peak || ''}</span><span>{midpoint || ''}</span><span>0</span></div>
      <div ref={scroll} className="analytics-scroll" onScroll={({ currentTarget }) => {
        // Resize can deliver a scroll event before ResizeObserver. Don't
        // interpret the previous viewport's end position as a user scroll.
        const range = currentTarget.scrollWidth - currentTarget.clientWidth;
        if (range === scrollRange.current) followLatest.current = range - currentTarget.scrollLeft <= 24;
      }}><div className="query-analytics-chart" style={{ '--bucket-count': buckets.length } as CSSProperties}>
        {buckets.map((bucket, index) => {
          const label = `${fullTime(bucket.start)} – ${fullTime(bucket.end)}，${bucket.count} 条，${coverageLabel[bucket.coverage]}`;
          return <a key={bucket.start} href={link({ start: bucket.start, end: bucket.end })} aria-label={label}
            onPointerEnter={() => setHovered(bucket.start)} onFocus={() => { setHovered(null); setFocused(bucket.start); }}
            data-query-focus={`bucket:${bucket.start}`} className={`query-analytics-bucket ${bucket.coverage}`}>
            <span className="query-analytics-bar" data-count={bucket.count}
              style={{ height: `${peak ? 100 * bucket.count / peak : 0}%` }} />
            {(buckets.length - 1 - index) % Math.ceil(buckets.length / 6) === 0 && <small>{localTime(bucket.start)}</small>}
          </a>;
        })}
      </div></div>
      {current && <div className="analytics-tooltip" role="tooltip">
        <span>{fullTime(current.start)} – {fullTime(current.end)}</span>
        <strong>{current.count.toLocaleString()} 条 · {coverageLabel[current.coverage]}</strong>
      </div>}
    </div>
    <p className="query-analytics-key">{Object.entries(coverageLabel).map(([key, label]) => <span key={key}><i className={key} />{label}</span>)}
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
      <a className="analytics-rank-link" href={href(item)} data-query-focus={`${title}:${item.value}`}
        style={{ '--rank-width': (item.count / largest * 100) + '%' } as CSSProperties}>
        {item.device_id ? <span className="source-address source-address-name">{item.name}</span>
          : owners ? <SourceAddress ip={item.value} name={owners[sourceAddressKey(item.value)]?.name} /> : <code>{item.value}</code>}
        <span>{item.count.toLocaleString()}</span></a>
    </li>)}</ul> : <p className="suite-note">暂无记录</p>}
    {items.length > 5 && <button type="button" className="analytics-rank-more" aria-expanded={open}
      onClick={() => toggle(title)}>{open ? '收起排行' : `查看其余 ${items.length - 5} 项`}</button>}
  </div>;
}
