import { Disclosure } from './ui';
import type { ReactNode } from 'react';
import { Activity, Database, Network } from 'lucide-react';
import { dnsAddress, entryListeners } from '../dnsListeners';
import { cacheSaveSummary, componentSummary, CORE } from '../runtimePresentation';
import { bytes, when } from '../suiteApi';
import type { RuntimeSnapshot } from '../suiteApi';
import { useSuite, useSuiteConfig } from '../suiteContext';
import { Empty, Section, Status } from './SuiteUI';
import TrendChart from './TrendChart';
import ConfigState from './ConfigState';
import '../pages/HomeWorkflow.css';

const updatePhase = { running: '正在更新', succeeded: '已完成', failed: '更新失败', interrupted: '上次更新中断' };
const updateStep = { recovery: '恢复旧规则', download: '下载或校验', ready: '等待核心就绪', apply: '应用与健康检查', record: '写入更新记录' };

export default function RuntimeStatus({ tasks }: { tasks?: ReactNode }) {
  const { caps, runtime, samples, paused, runtimeStale } = useSuite();
  if (!caps) return null;
  const endpoints = entryListeners(runtime);
  const addresses = [...new Set(endpoints.map(endpoint => dnsAddress(endpoint.address, endpoint.port)))];
  const layers = runtime?.layers ?? {};
  const auxiliary = Object.keys(runtime?.components ?? {}).filter(name => !CORE.includes(name));
  const cacheSave = cacheSaveSummary(runtime?.redis);
  const update = runtime?.rule_update;
  return <div className="suite-page suite-runtime-status">
    <div className="suite-toolbar"><p className="suite-muted">更新于 {when(runtime?.sampled_at)} · {paused ? '自动刷新已暂停' : runtimeStale ? '数据过期' : '每 5 秒刷新'}</p></div>
    <div className="suite-home-summary">
      <Section title={caps.deployment === 'container' ? '容器内 DNS 监听' : 'DNS 进程监听'} icon={Network}><strong className="suite-home-value suite-home-address">{addresses.length ? <code>{addresses.join(' · ')}</code> : '未确认'}</strong><p className="suite-note">{endpoints.length ? `${[...new Set(endpoints.map((item) => item.transport.toUpperCase()))].join(' / ')} · ${runtime?.dns?.entry_component}` : '尚未取得入口进程的监听证据'}</p><Disclosure title="接入信息"><p className="suite-note">{endpoints.some((item) => item.wildcard) ? '通配监听地址不能填写为设备 DNS，请确认主机的局域网 IP。' : '监听记录来自进程 socket，不代表终端查询已经过此服务。'}{caps.deployment === 'container' && '宿主机映射端口需另行核对。'}</p><p className="suite-note">来源：Linux 进程监听 · 服务网络空间。<a href="#/settings?tab=service&section=commands">主机命令</a></p></Disclosure></Section>
      <Section title="Redis 缓存" icon={Database}><strong className="suite-home-value">{runtime?.redis?.available ? bytes(runtime.redis.info?.used_memory) : '未采集'}</strong><p className="suite-note">{runtime?.redis?.available ? runtime.redis.info?.maxmemory === 0 ? '未设置 Redis 上限' : `上限 ${bytes(runtime.redis.info?.maxmemory)}` : '等待缓存数据'}</p><p className="suite-note">{cacheSave.value}</p><a href="#/system?tab=cache">缓存与快照</a></Section>
    </div>
    {tasks}
    {update && <Section title="原生规则更新">
      <strong>{updatePhase[update.phase]}{update.failed_step && ' · ' + updateStep[update.failed_step]}</strong>
      <p className="suite-note">最近成功 {when(update.last_success_at)}
        {update.next_attempt_at && <> · 计划重试或更新 {when(update.next_attempt_at)}</>}</p>
      {update.recovery_pending && <p role="alert">有未完成的规则事务。下次更新会先恢复旧规则，请检查更新日志。</p>}
      {caps.permissions.maintain && <a href="#/system?tab=logs&component=updater">查看更新日志</a>}
    </Section>}
    <Section title="核心组件" subtitle="进程状态；停止不等于未启用" icon={Activity}><div className="suite-home-components">{CORE.map((name) => <Component key={name} name={name} runtime={runtime} />)}</div></Section>
    <Section title="解析通道" subtitle="按通道统计；不代表入口总量" icon={Activity}>
      <div className="suite-table-scroll"><table className="info-table"><thead><tr><th>通道</th><th>查询速率（QPS）</th><th>缓存命中率</th><th>采集状态</th></tr></thead><tbody>{([['recursive', '递归'], ['forward', '转发']] as const).map(([key, label]) => { const layer = layers[key]; return <tr key={key}><td>{label}</td><td>{layer?.available ? layer.qps ?? '—' : '—'}</td><td>{layer?.available && layer.cache_hit_ratio != null ? `${(layer.cache_hit_ratio * 100).toFixed(1)}%` : '—'}</td><td>{!layer?.available ? '不可用' : !layer.comparable ? '等待可比较样本' : '已采集'}</td></tr>; })}</tbody></table></div>
      <details className="suite-home-trends"><summary>查看查询与缓存趋势</summary><div className="suite-chart-pair"><TrendChart samples={samples} field="recursive" label="递归 QPS" unit="次 / 秒" /><TrendChart samples={samples} field="forward" label="转发 QPS" unit="次 / 秒" color="var(--accent-purple)" /><TrendChart samples={samples} field="recursiveHit" label="递归命中率" unit="命中率" color="var(--accent-teal)" /><TrendChart samples={samples} field="forwardHit" label="转发命中率" unit="命中率" color="var(--accent-amber)" /></div><p className="suite-note">无请求不计算比例，采集缺口不连线。</p></details>
    </Section>
    <details className="suite-home-auxiliary"><summary>辅助服务（{auxiliary.length}）</summary><div className="suite-home-components">{auxiliary.map((name) => <Component key={name} name={name} runtime={runtime} />)}</div></details>
    {caps.permissions.configure && <Section title="配置状态"><ConfigState compact /></Section>}
  </div>;
}

function Component({ name, runtime }: { name: string; runtime: RuntimeSnapshot | null }) {
  const { caps } = useSuiteConfig();
  const item = runtime?.components[name];
  if (!item) return <div className="suite-home-component"><strong>{name}</strong><Status value="neutral" label="未采集" /></div>;
  const summary = componentSummary(name, item);
  const layer = runtime?.layers[name === 'unbound-raw' ? 'recursive' : name === 'unbound-forward' ? 'forward' : ''];
  const listeners = runtime?.dns?.listeners[name];
  return <details className="suite-home-component"><summary><span><strong>{summary.label}</strong><small>{summary.description}</small></span><Status value={summary.tone} label={summary.status} /></summary>
    <dl className="suite-kpi-list suite-detail-list"><div><dt>PID</dt><dd>{item.pid || '—'}</dd></div><div><dt>启动时间</dt><dd>{when(item.start)}</dd></div><div><dt>退出码</dt><dd>{item.exitstatus ?? '—'}</dd></div><div><dt>进程状态</dt><dd>{item.statename}</dd></div>{layer && <div><dt>累计查询</dt><dd>{layer.counters?.['total.num.queries']?.toLocaleString() ?? '—'}</dd></div>}{listeners && <div><dt>监听</dt><dd>{listeners.available ? listeners.endpoints.map((endpoint) => `${dnsAddress(endpoint.address, endpoint.port)} / ${endpoint.transport.toUpperCase()}`).join(' · ') || '未观察到监听 socket' : '未确认'}</dd></div>}</dl>
    {layer && !layer.available && <Empty title="通道数据不可用">{layer.error ?? '尚未取得通道统计'}</Empty>}<div className="suite-local-links">{caps?.permissions.maintain && <a href={`#/system?tab=logs&component=${encodeURIComponent(name)}`}>最近日志</a>}{(caps?.permissions.configure || name === 'redis') && <a href={name === 'redis' ? '#/system?tab=cache' : name.startsWith('unbound') ? '#/advanced?file=unbound_custom.conf' : '#/env'}>相关配置</a>}</div>
  </details>;
}
