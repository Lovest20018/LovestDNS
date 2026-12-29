import { cacheRates, componentTitle, hitRate, runtimeWarnings } from '../runtimePresentation';
import { Disclosure } from './ui';
import type { ReactNode } from 'react';
import { Activity, AlertTriangle, Database, Network, RefreshCw, ShieldCheck } from 'lucide-react';
import { dnsAddress, entryListeners } from '../dnsListeners';
import { cacheSaveSummary, componentSummary, CORE } from '../runtimePresentation';
import { RULE_UPDATE_PHASES, RULE_UPDATE_STEPS, ruleUpdateSummary } from '../overviewState';
import { bytes, when } from '../suiteApi';
import type { RuntimeSnapshot } from '../suiteApi';
import { useSuite, useSuiteConfig } from '../suiteContext';
import { Empty, Notice, Section, Status } from './SuiteUI';
import TrendChart from './TrendChart';
import CompatibilityTemplates from './CompatibilityTemplates';
import ConfigState from './ConfigState';
import '../pages/HomeWorkflow.css';

const RESOLVER_SOURCE_LABELS: Record<string, string> = {
  'download.dnscrypt.info': 'download.dnscrypt.info',
  'raw.githubusercontent.com': 'GitHub Raw',
  'cdn.jsdelivr.net': 'jsDelivr',
  'bundled-seed': '安装包内置清单',
  'local-disk': '本地磁盘清单',
  'last-known-good': '最近验证快照',
};

const RESOLVER_RESULT_LABELS: Record<string, string> = {
  updated: '已更新到新版',
  up_to_date: '已是最新',
  repaired: '已自动恢复到较新版本',
  rollback_blocked: '已拦截旧版本回退',
  failed: '刷新失败（已保留上次验证版本）',
  unmanaged: '自定义模板托管中',
};

export default function RuntimeStatus({ tasks }: { tasks?: ReactNode }) {
  const { caps, runtime, samples, paused, runtimeStale, error, runtimeError } = useSuite();
  if (!caps) return null;
  const endpoints = entryListeners(runtime);
  const addresses = [...new Set(endpoints.map(endpoint => dnsAddress(endpoint.address, endpoint.port)))];
  const layers = runtime?.layers ?? {};
  const auxiliary = Object.keys(runtime?.components ?? {}).filter(name => !CORE.includes(name));
  const cacheSave = cacheSaveSummary(runtime?.redis);
  const update = runtime?.rule_update;
  const resolvers = runtime?.dnscrypt_resolvers;
  const historical = paused || runtimeStale || !!error || !!runtimeError;
  const ruleAlert = ruleUpdateSummary(update, {
    historical,
    sampledAt: runtime?.sampled_at,
    formatTime: when,
  });
  const updateTone = !update ? 'neutral' : update.recovery_pending ? (update.phase === 'failed' || update.failed_step === 'recovery' ? 'error' : 'warning')
    : update.phase === 'succeeded' ? 'good' : update.phase === 'failed' || update.phase === 'interrupted' ? 'warning' : 'neutral';
  const resolverAlerts = resolvers?.resolver_alerts;
  const resolverBadge = !resolvers ? null
    : !resolvers.service_healthy ? { tone: 'error' as const, label: '加密上游不可用' }
      : (resolverAlerts?.total ?? 0) > 0 ? { tone: 'warning' as const, label: `服务正常 · ${resolverAlerts?.total} 条节点校验告警` }
        : { tone: 'good' as const, label: resolvers.live_servers != null ? `服务正常 · ${resolvers.live_servers} 个可用节点` : '服务正常' };
  return <div className="suite-page suite-runtime-status">
    <div className="suite-toolbar"><p className="suite-muted">{historical && runtime ? `旧快照 · 采样于 ${when(runtime.sampled_at)}` : `更新于 ${when(runtime?.sampled_at)}`} · {paused ? '自动刷新已暂停' : runtimeStale || error || runtimeError ? '连接中断或数据过期' : '每 5 秒刷新'}</p></div>
    {runtimeWarnings(runtime).filter(item => item.id !== 'templates').map(item => <Notice key={item.id} tone="warning">
      {historical && '旧快照 · '}{item.message} <a href={item.href}>{item.label}</a> <a href="#/settings?tab=service&section=commands">主机配置</a>
    </Notice>)}
    {!!runtime?.compatibility_templates?.length && <CompatibilityTemplates key={runtime.compatibility_templates.join()} names={runtime.compatibility_templates} />}
    <div className="suite-home-summary">
      <Section title="DNS 进程监听" icon={Network}><strong className="suite-home-value suite-home-address">{addresses.length ? <code>{addresses.join(' · ')}</code> : '未确认'}</strong><p className="suite-note">{endpoints.length ? `${[...new Set(endpoints.map((item) => item.transport.toUpperCase()))].join(' / ')} · ${runtime?.dns?.entry_component}` : '尚未取得入口进程的监听证据'}</p><Disclosure title="接入信息"><p className="suite-note">{endpoints.some((item) => item.wildcard) ? '通配监听地址不能填写为设备 DNS，请确认主机的局域网 IP。' : '监听记录来自进程 socket，不代表终端查询已经过此服务。'}</p><p className="suite-note">来源：Linux 进程监听 · 服务网络空间。<a href="#/settings?tab=service&section=commands">主机命令</a></p></Disclosure></Section>
      <Section title="持久共享缓存" icon={Database}><strong className="suite-home-value">{runtime?.redis?.available ? bytes(runtime.redis.info?.used_memory) : '未采集'}</strong><p className="suite-note">{runtime?.redis?.available ? runtime.redis.info?.maxmemory === 0 ? '未设置 Redis 上限' : `上限 ${bytes(runtime.redis.info?.maxmemory)}` : '等待缓存数据'}</p><p className="suite-note">{cacheSave.value}</p><a href="#/system?tab=cache">缓存与快照</a></Section>
    </div>
    {tasks}
    {update && <Section title="原生规则更新" icon={update.recovery_pending || update.phase === 'failed' || update.phase === 'interrupted' ? AlertTriangle : RefreshCw}
      actions={<Status value={updateTone} label={update.recovery_pending ? '待恢复 · 暂缓重启' : RULE_UPDATE_PHASES[update.phase]} />}>
      <strong>{RULE_UPDATE_PHASES[update.phase]}{update.failed_step && ' · ' + RULE_UPDATE_STEPS[update.failed_step]}</strong>
      <p className="suite-note">最近成功 {when(update.last_success_at)}
        {update.next_attempt_at && <> · 计划重试或更新 {when(update.next_attempt_at)}</>}</p>
      {update.recovery_pending && <Notice tone={ruleAlert?.tone ?? 'warning'}>
        {ruleAlert?.detail} {ruleAlert?.restartNote}
      </Notice>}
      <div className="suite-local-links">
        <a href="#/system?tab=logs&component=updater">查看更新日志</a>
        {update.recovery_pending && <a href="#/settings?tab=service&section=commands">主机维护命令</a>}
      </div>
    </Section>}
    {resolvers && resolverBadge && <Section title="DNSCrypt 节点清单与校验" icon={resolvers.service_healthy ? ShieldCheck : AlertTriangle}
      actions={<Status value={resolverBadge.tone} label={resolverBadge.label} />}>
      <dl className="suite-kpi-list suite-detail-list">
        <div><dt>节点清单签名时间</dt><dd>{when(resolvers.public_resolvers?.signed_at ?? undefined)}</dd></div>
        <div><dt>最近更新时间</dt><dd>{when(resolvers.public_resolvers?.updated_at ?? resolvers.last_check_at ?? undefined)}</dd></div>
        <div><dt>清单来源</dt><dd>{resolvers.public_resolvers?.source_host ? (RESOLVER_SOURCE_LABELS[resolvers.public_resolvers.source_host] ?? resolvers.public_resolvers.source_host) : '未采集'}</dd></div>
        <div><dt>防回退保护</dt><dd>{resolvers.managed ? (resolvers.rollback_blocked_count > 0 ? `已开启 · 已拦截 ${resolvers.rollback_blocked_count} 次旧版回退` : '已开启') : '自定义模板（未接管）'}</dd></div>
        {resolvers.relays?.signed_at && <div><dt>中继清单签名时间</dt><dd>{when(resolvers.relays.signed_at)}</dd></div>}
        {resolvers.last_result && <div><dt>最近检查结果</dt><dd>{RESOLVER_RESULT_LABELS[resolvers.last_result] ?? resolvers.last_result}</dd></div>}
      </dl>
      {!resolvers.service_healthy && <Notice tone="error">加密上游进程未就绪或无可用节点，请检查 DNSCrypt 日志与外网连接。</Notice>}
      {resolvers.service_healthy && (resolverAlerts?.total ?? 0) > 0 && <Notice tone="warning">
        最近一轮节点证书刷新检测到 {resolverAlerts?.total} 条公网节点校验告警（签名错误 {resolverAlerts?.signature_failures ?? 0} · 证书指纹不匹配 {resolverAlerts?.cert_hash_failures ?? 0} · 即将过期 {resolverAlerts?.cert_expiring ?? 0}）
        {!!resolverAlerts?.recent_resolvers?.length && <>：{resolverAlerts.recent_resolvers.join('、')}</>}。
        单个公网节点校验失败会被自动跳过，当前仍有 {resolvers.live_servers ?? '多个'} 个可用节点，不代表本地 DNS 服务故障。
      </Notice>}
      <div className="suite-local-links">
        <a href="#/system?tab=logs&component=dnscrypt">查看 DNSCrypt 日志</a>
        <a href="#/system?tab=logs&component=updater">查看更新日志</a>
      </div>
    </Section>}
    <Section title="核心组件" subtitle="按当前进程状态显示" icon={Activity}><div className="suite-home-components">{CORE.map((name) => <Component key={name} name={name} runtime={runtime} />)}</div></Section>
    <Section title="解析通道" subtitle="按通道统计；不代表入口总量" icon={Activity}>
      <table className="info-table runtime-channels">
        <thead><tr><th>通道</th><th>QPS</th><th>有效命中率</th><th>采集状态</th></tr></thead>
        <tbody>{([['recursive', '国内递归'], ['forward', '境外转发']] as const).map(([key, label]) => {
          const layer = layers[key];
          const { effective, reuse } = cacheRates(layer);
          return <tr key={key}><td>{label}</td><td>{layer?.available ? layer.qps ?? '—' : '—'}</td>
            <td>{hitRate(effective)}{!!reuse && <small>含过期复用 {hitRate(reuse)}</small>}</td>
            <td>{!layer?.available ? '不可用' : !layer.comparable ? '等待可比较样本' : '已采集'}</td></tr>;
        })}</tbody>
      </table>
      <details className="suite-home-trends"><summary>查看查询与缓存趋势</summary><div className="suite-chart-pair"><TrendChart samples={samples} field="recursive" label="递归每秒查询数" unit="次 / 秒" /><TrendChart samples={samples} field="forward" label="转发每秒查询数" unit="次 / 秒" color="var(--accent-purple)" /><TrendChart samples={samples} field="recursiveHit" label="递归新鲜命中率" unit="命中率" color="var(--accent-teal)" /><TrendChart samples={samples} field="forwardHit" label="转发新鲜命中率" unit="命中率" color="var(--accent-amber)" /></div><p className="suite-note">趋势按相邻采样间隔计算。无请求不计算比例，采集缺口不连线。</p></details>
    </Section>
    <details className="suite-home-auxiliary"><summary>辅助服务（{auxiliary.length}）</summary><div className="suite-home-components">{auxiliary.map((name) => <Component key={name} name={name} runtime={runtime} />)}</div></details>
    <Section title="配置状态"><ConfigState compact /></Section>
  </div>;
}

function Component({ name, runtime }: { name: string; runtime: RuntimeSnapshot | null }) {
  const { caps } = useSuiteConfig();
  const item = runtime?.components[name];
  const title = componentTitle(name);
  const heading = <strong>{title}{title !== name && <code>{name}</code>}</strong>;
  if (!item) return <div className="suite-home-component">{heading}<Status value="neutral" label="未采集" /></div>;
  const summary = componentSummary(name, item, runtime?.dns?.socks_enabled);
  const layer = runtime?.layers[name === 'unbound-raw' ? 'recursive' : name === 'unbound-forward' ? 'forward' : ''];
  const listeners = runtime?.dns?.listeners[name];
  return <details className="suite-home-component"><summary><span>{heading}<small>{summary.description}</small></span><Status value={summary.tone} label={summary.status} /></summary>
    <dl className="suite-kpi-list suite-detail-list"><div><dt>进程编号（PID）</dt><dd>{item.pid || '—'}</dd></div><div><dt>启动时间</dt><dd>{when(item.start)}</dd></div><div><dt>退出码</dt><dd>{item.exitstatus ?? '—'}</dd></div><div><dt>进程状态</dt><dd>{summary.status}（{item.statename}）</dd></div>{layer && <div><dt>累计查询</dt><dd>{layer.counters?.['total.num.queries']?.toLocaleString() ?? '—'}</dd></div>}{listeners && <div><dt>监听</dt><dd>{listeners.available ? listeners.endpoints.map((endpoint) => `${dnsAddress(endpoint.address, endpoint.port)} / ${endpoint.transport.toUpperCase()}`).join(' · ') || '未检测到监听端口' : '未确认'}</dd></div>}</dl>
    {layer && !layer.available && <Empty title="通道数据不可用">{layer.error ?? '尚未取得通道统计'}</Empty>}<div className="suite-local-links">{caps && <a href={`#/system?tab=logs&component=${encodeURIComponent(name)}`}>最近日志</a>}{(caps || name === 'redis') && <a href={name === 'redis' ? '#/system?tab=cache' : name.startsWith('unbound') ? '#/advanced?file=unbound_custom.conf' : '#/env'}>相关配置</a>}</div>
  </details>;
}
