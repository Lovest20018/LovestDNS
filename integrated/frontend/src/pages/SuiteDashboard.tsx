import { responseLabel } from '../dnsPresentation';
import { Activity, ArrowUpRight, Copy, Network, Radio, Shield } from 'lucide-react';
import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import { useSuite } from '../suiteContext';
import type { ProbeSample } from '../suiteContext';
import { filterStatus, useFilterView } from '../filterContext';
import { filterPreviewHref } from '../filterApi';
import { when } from '../suiteApi';
import { Notice, Offline } from '../components/SuiteUI';
import { componentLabel, componentSummary, CORE, runtimeWarnings } from '../runtimePresentation';
import { deviceDnsAddress, dnsAddress, entryListeners } from '../dnsListeners';
import { processFingerprint } from '../queryEvidence';
import { copyTextFromPage } from '../copyText';
import { Badge } from '../components/ui/Badge';
import QueryAnalytics, { CacheSummary } from '../components/QueryAnalytics';
import { isActiveTask, taskLabel, TASK_NAMES, useMaintenance } from '../maintenanceContext';
import { ruleUpdateSummary, runtimeOverviewState } from '../overviewState';
import './SuitePage.css';
import './HomeWorkflow.css';

const severity = { error: 0, warning: 1, info: 2 } as const;
type HomeAlert = { id: string; tone: keyof typeof severity; priority?: number; content: ReactNode };

function probeResultText(sample: ProbeSample) {
  const { responded, status, rcode } = sample.result;
  if (sample.resolved) return '取得 A 记录';
  if (status === 'timeout') return '等待 DNS 应答超时';
  if (responded) return rcode && rcode !== 'NOERROR' ? responseLabel(rcode) : 'DNS 已应答，未取得 IPv4 地址（A）';
  return '未收到有效 DNS 应答';
}

function DnsEntryAddress({ addresses, target }: { addresses: string[]; target: ReturnType<typeof deviceDnsAddress> }) {
  const [feedback, setFeedback] = useState<'copied' | 'failed' | null>(null);
  useEffect(() => {
    if (feedback !== 'copied') return;
    const timer = window.setTimeout(() => setFeedback(null), 2000);
    return () => window.clearTimeout(timer);
  }, [feedback]);
  if (!addresses.length && !target) return <strong className="suite-home-address">监听待确认</strong>;
  return <div className="suite-home-address-row">
    <strong className="suite-home-address"><code>{target?.address ?? addresses.join(' · ')}</code></strong>
    {target && <button type="button" className="btn btn-secondary btn-sm" aria-label="复制监听地址"
      onClick={async () => setFeedback(await copyTextFromPage(target.address) ? 'copied' : 'failed')}>
      <Copy size={14} aria-hidden="true" /><span aria-live="polite">{feedback === 'copied' ? '已复制' : '复制'}</span>
    </button>}
    {!target ? <small>此监听地址不能直接用作设备 DNS，请确认主机的局域网 IP。</small>
      : (target.configured || addresses.length > 1) && <small>
        {target.configured && '配置公布地址 · '}进程监听 {addresses.join(' · ') || '待确认'}
      </small>}
    {feedback === 'failed' && <p role="status">自动复制失败，可选中监听地址手动复制。</p>}
  </div>;
}

export default function SuiteDashboard() {
  const { caps, runtime, loading, paused, runtimeStale, runtimeError, error,
    probe: check, probeChecking: checking, probeError: checkError, runProbe } = useSuite();
  const filter = useFilterView();
  const { tasks, submission, readError } = useMaintenance();
  const result = check?.result;
  const probeSamples = Object.values(result?.tests ?? {});
  const probeTimes = probeSamples.map(sample => Date.parse(sample.result.checked_at ?? '') / 1000).filter(Number.isFinite);
  const probeTime = probeTimes.length ? Math.max(...probeTimes) : undefined;
  const active = tasks.find(isActiveTask);
  const latest = active ?? tasks[0];
  const shownSubmission = !active && submission && (submission.phase !== 'failed' || !latest) ? submission : null;
  const configTasks = tasks.filter(task => task.action !== 'save_redis_snapshot');
  const activeConfig = configTasks.find(isActiveTask);
  const latestConfigUpdate = Math.max(0, ...configTasks.map(task => task.updated));
  const currentProcess = processFingerprint(runtime);
  // Check task and sample times on the service clock, even if the browser clock differs.
  const probeHistorical = !!check && (!currentProcess || check.expired || checking || !!checkError || !!activeConfig
    || !!readError || !!error || !!runtimeError || paused || runtimeStale || check.process !== currentProcess
    || (latestConfigUpdate > 0 && (probeTimes.length !== probeSamples.length || Math.min(...probeTimes) <= latestConfigUpdate)));
  if (!caps) return loading && !error ? <p role="status">正在连接 DNS 实例…</p> : <Offline />;
  const components = runtime?.components ?? {};
  const auxiliary = Object.keys(components).filter((name) => !CORE.includes(name));
  const problems = auxiliary.filter((name) => ['warning', 'error'].includes(componentSummary(name, components[name]).tone));
  const endpoints = entryListeners(runtime);
  const target = deviceDnsAddress(runtime);
  const addresses = [...new Set(endpoints.map((endpoint) => dnsAddress(endpoint.address, endpoint.port)))];
  const transports = [...new Set(endpoints.map((endpoint) => endpoint.transport.toUpperCase()))];
  const entryComponent = runtime?.dns?.entry_component ? componentLabel(runtime.dns.entry_component) : '待确认';
  const entryMode = runtime?.dns?.mode === 'automatic' ? '自动分流' : runtime?.dns?.mode === 'manual' ? '手动配置' : '待确认';
  const overview = runtimeOverviewState({
    loading, runtime, paused, runtimeStale, error, runtimeError, formatTime: when,
  });
  const historical = overview.historical;
  const ruleAlert = ruleUpdateSummary(runtime?.rule_update, {
    historical,
    sampledAt: runtime?.sampled_at,
    formatTime: when,
  });
  const alerts: HomeAlert[] = [];
  for (const item of runtimeWarnings(runtime)) alerts.push({
    id: item.id, tone: 'warning', priority: item.id === 'forward' ? 1 : 4,
    content: <>{historical && '旧快照 · '}{item.message} <a href={item.href}>{item.label}</a></>,
  });
  if (ruleAlert) {
    alerts.push({
      id: 'rule-update',
      tone: ruleAlert.tone,
      priority: ruleAlert.recoveryPending ? 0 : 1,
      content: <div className="suite-home-rule-alert">
        <strong>{ruleAlert.title}</strong>
        <span>{ruleAlert.detail}{ruleAlert.restartNote && ` ${ruleAlert.restartNote}`}{ruleAlert.historicalNote && `（${ruleAlert.historicalNote}）`}</span>
        <span className="suite-home-rule-links">{ruleAlert.links.map(item => <a key={item.href} href={item.href}>{item.label}</a>)}</span>
      </div>,
    });
  }
  if (!activeConfig && (runtime?.error || runtimeError)) {
    alerts.push({
      id: 'core',
      tone: 'error',
      priority: 1,
      content: <>{runtime?.error || runtimeError}{runtime && runtimeError && !runtime.error && `（下方保留采样于 ${when(runtime.sampled_at)} 的旧快照）`}</>,
    });
  }
  else if (!activeConfig && runtime && (!runtime.ready || !runtime.core_healthy)) alerts.push({
    id: 'core', tone: 'warning', priority: 2, content: <>{historical && '旧快照 · '}核心组件需检查。<a href="#/system?tab=logs&component=bootstrap">查看启动日志</a></>,
  });
  if (problems.length) alerts.push({
    id: 'auxiliary', tone: 'warning', priority: 3, content: <>{historical && '旧快照 · '}辅助服务需检查。{problems.map((name, i) => <span key={name}>
      {i > 0 && '、'}<a href={`#/system?tab=logs&component=${encodeURIComponent(name)}`}>{name}</a>
    </span>)}</>,
  });
  if (shownSubmission) {
    const phase = shownSubmission.phase;
    alerts.push({ id: 'submission', tone: phase === 'failed' ? 'error' : phase === 'uncertain' ? 'warning' : 'info', priority: 2,
      content: <a href="#/system?tab=tasks">{TASK_NAMES[shownSubmission.action]} · {phase === 'sending' ? '正在提交' : phase === 'failed' ? '提交失败' : '正在核对受理记录'}</a> });
  } else if (latest?.state === 'failed') alerts.push({
    id: 'task', tone: 'warning', priority: 4, content: <a href="#/system?tab=tasks">{taskLabel(latest)} · 查看任务详情</a>,
  });
  const [firstAlert, ...otherAlerts] = alerts.sort((a, b) => (severity[a.tone] - severity[b.tone]) || ((a.priority ?? 5) - (b.priority ?? 5)));
  const filterHistorical = !!(filter.error || paused || error);
  return <div className="suite-page suite-home">
    <div className="suite-home-control">
      <section className="card suite-home-health" data-task={!!activeConfig} data-healthy={overview.healthy && !activeConfig}
        data-stale={historical} data-state={overview.mode} aria-label="DNS 状态与待处理操作">
        <div className="suite-home-health-main">
          <p className="suite-home-instance"><span className="suite-home-instance-name"><Network size={15} aria-hidden="true" /><span>{caps.name}</span></span>
            <Badge tone={activeConfig ? error || readError ? 'warning' : 'accent' : overview.badge.tone}>{activeConfig ? error || readError ? '任务待核对' : '维护中' : overview.badge.label}</Badge></p>
          <div role="status">
            <h2><Activity size={21} aria-hidden="true" />{activeConfig ? `${error || readError ? '上次看到 · ' : ''}${taskLabel(activeConfig)}` : overview.title}</h2>
            <p>{activeConfig ? `任务更新于 ${when(activeConfig.updated)}` : overview.subtitle}</p>
          </div>
          <div className="suite-home-actions">
            {activeConfig && <a className="btn btn-primary" href="#/system?tab=tasks">查看任务进度</a>}
            <a href="#/system?tab=status">查看运行状态<ArrowUpRight size={13} aria-hidden="true" /></a>
            <a href="#/diagnostics?tab=query&help=device">检查设备接入<ArrowUpRight size={13} aria-hidden="true" /></a>
            {!activeConfig && <button className="btn btn-primary btn-sm" disabled={checking || !!error} onClick={() => void runProbe()}>
              {checking ? '正在测试解析…' : '测试本机解析'}</button>}
          </div>
          <div className="suite-probe-region" aria-live="polite" aria-atomic="true">
            {checking && <p>正在向本机 DNS 查询两个样本域名…</p>}
            {checkError && <div className="suite-probe-result is-failed">
              <strong>未能完成本机解析测试</strong>
              <p>请重新测试，或在「查询与诊断」中单独查询域名。</p>
              <details><summary>请求详情</summary><p>{checkError}</p></details>
            </div>}
            {result && <div className={`suite-probe-result ${probeHistorical ? 'is-historical' : result.pass ? 'is-passed' : 'is-failed'}`}>
              <strong>{probeHistorical && '历史样本 · '}{result.pass ? '本机解析测试通过' : '部分或全部样本解析失败'}</strong>
              <small className="suite-probe-summary">{dnsAddress(result.server, result.port)} · {probeSamples.filter(sample => sample.resolved).length} / {probeSamples.length} 个域名取得 A 记录</small>
              <ul>{probeSamples.map(sample => <li key={sample.domain}>
                <code>{sample.domain}</code><Badge tone={probeHistorical ? 'neutral' : sample.resolved ? 'good' : 'error'}>{probeResultText(sample)}</Badge>
                {typeof sample.result.elapsed_ms === 'number' && <small className="suite-probe-latency">{sample.result.elapsed_ms} ms</small>}
                {!sample.resolved && <a href={`#/diagnostics?tab=query&domain=${encodeURIComponent(sample.domain)}`}>
                  主动查询<ArrowUpRight size={13} aria-hidden="true" />
                </a>}
              </li>)}</ul>
              <small>从本机服务发起 · {probeTime !== undefined ? when(probeTime) : '查询时间未返回'}</small>
            </div>}
          </div>
        </div>
      </section>
      <section aria-label="入口与防护" className="card suite-home-followup suite-home-entry">
        <div><h3><Radio size={16} aria-hidden="true" />DNS 监听入口</h3>
          <DnsEntryAddress key={target?.address ?? addresses.join('|')} addresses={addresses} target={target} />
          {runtime?.dns && <dl className="suite-home-entry-meta">
            <div><dt>入口组件</dt><dd>{entryComponent}</dd></div>
            <div><dt>监听协议</dt><dd>{transports.length ? transports.join(' / ') : '待确认'}</dd></div>
            <div><dt>运行模式</dt><dd>{entryMode}</dd></div>
          </dl>}
          {historical && runtime && <small className="suite-home-stale-time">旧快照 · 采样于 {when(runtime.sampled_at)}</small>}
          {!runtime && overview.mode === 'loading' && <small>正在读取监听状态…</small>}</div>
        {caps.features.dns_filter && <div><h3><Shield size={16} aria-hidden="true" />广告过滤</h3>
          <a href="#/filter"><Badge tone={filterHistorical ? 'warning' : filterStatus(filter.state) === '过滤生效' ? 'good' : 'neutral'}>{(filterHistorical ? '上次读取 · ' : '') + filterStatus(filter.state)}</Badge></a>
          {filter.state?.draft && <p className="suite-home-review"><a href={filterPreviewHref(filter.state.draft)}>订阅待复核 · {filter.state.draft.name}</a></p>}</div>}
      </section>
    </div>
    {firstAlert && <div className="suite-home-alerts">
      <Notice tone={firstAlert.tone}>{firstAlert.content}</Notice>
      {otherAlerts.length > 0 && <details className="suite-home-alerts-more">
        <summary>另有 {otherAlerts.length} 项待处理提醒</summary>
        <div>{otherAlerts.map(alert => <Notice key={alert.id} tone={alert.tone}>{alert.content}</Notice>)}</div>
      </details>}
    </div>}
    {caps.features.query_recording
      ? <QueryAnalytics key={caps.instance_id} instance={caps.instance_id} paused={paused} />
      : <CacheSummary data={null} retained={false} />}

  </div>;
}
