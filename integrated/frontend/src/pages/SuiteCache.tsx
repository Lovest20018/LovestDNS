import { ProgressBar } from '../components/ui';
import { Database } from 'lucide-react';
import { useSuite } from '../suiteContext';
import { bytes, when } from '../suiteApi';
import { cacheRates, hitRate, redisMetrics, runtimeWarnings } from '../runtimePresentation';
import { Section, Notice, Offline } from '../components/SuiteUI';
import SuiteMaintenance from '../components/SuiteMaintenance';
import './SuitePage.css';
export default function SuiteCache() {
  const { caps, runtime, paused, runtimeStale } = useSuite();
  if (!caps) return <Offline />;
  const info = runtime?.redis?.info;
  const memoryNames: Record<string,string> = { message: '消息缓存', rrset: '记录集缓存', dnscrypt_shared_secret: 'DNSCrypt 共享密钥缓存', dnscrypt_nonce: 'DNSCrypt 随机数缓存' };
  const redis = redisMetrics(runtime?.redis);
  const warning = runtimeWarnings(runtime).find(item => item.id === 'templates');
  const counters = { queries: '累计查询', cachehits: '新鲜内存命中', expired: '过期缓存复用', prefetch: '预取' };
  return <div className="suite-page suite-cache">
    <div className="suite-toolbar"><p className="suite-muted">更新于 {when(runtime?.sampled_at)}</p>
      <a className="btn btn-secondary btn-sm" href="#/ttl">编辑 TTL 规则</a></div>
    {(paused || runtimeStale) && <Notice>历史快照 · {paused ? '自动刷新已暂停' : '数据过期'}</Notice>}
    {warning && <Notice tone="warning">{warning.message} <a href={warning.href}>{warning.label}</a></Notice>}
    <Section title="持久共享缓存" subtitle="Redis" icon={Database}>
      <dl className="suite-kpi-list shared-cache-metrics">
        <div><dt>键查询命中率</dt><dd>{hitRate(redis.ratio)}</dd></div>
        <div><dt>RDB 文件大小</dt><dd>{bytes(runtime?.persistence?.rdb_bytes)}</dd></div>
        <div><dt>已用内存 / 内存上限</dt><dd>{bytes(info?.used_memory)} / {info?.maxmemory === 0 ? '未设置' : bytes(info?.maxmemory)}</dd></div>
        <div><dt>数据库 0 键数</dt><dd>{redis.db0?.toLocaleString() ?? '—'}</dd></div>
        <div><dt>数据库 1 键数</dt><dd>{redis.db1?.toLocaleString() ?? '—'}</dd></div>
        <div><dt>淘汰计数</dt><dd>{redis.evicted?.toLocaleString() ?? '—'}</dd></div>
      </dl>
      <p className="suite-note">Redis 累计键命中次数 ÷（命中次数 + 未命中次数）。一次 DNS 查询可能读取多个键，也可能无需访问 Redis。</p>
      {typeof info?.maxmemory === 'number' && info.maxmemory > 0 && typeof info.used_memory === 'number' &&
        <div className="redis-memory"><div><strong>共享缓存内存占用</strong>
          <span>{bytes(info.used_memory)} / {bytes(info.maxmemory)} · {(100 * info.used_memory / info.maxmemory).toFixed(1)}%</span></div>
          <ProgressBar label="共享缓存内存占用" value={info.used_memory} max={info.maxmemory} /></div>}
      {runtime?.redis?.error && <Notice tone="warning">{runtime.redis.error}</Notice>}
    </Section>
    <div className="cache-layers">{(['recursive', 'forward'] as const).map(name => {
      const layer = runtime?.layers[name];
      const { effective, fresh, reuse } = cacheRates(layer);
      return <Section key={name} title={name === 'recursive' ? '国内递归缓存' : '境外转发缓存'} subtitle="Unbound 进程累计" icon={Database}>
        <dl className="suite-kpi-list">
          <div><dt>有效缓存命中率{reuse != null && '（含过期复用）'}</dt><dd>{hitRate(effective)}</dd></div>
          <div><dt>新鲜内存命中率</dt><dd>{hitRate(fresh)}</dd></div>
          <div><dt>过期复用率</dt><dd>{hitRate(reuse)}</dd></div>
          <div><dt>{layer?.window_seconds ? `近 ${Math.round(layer.window_seconds)} 秒` : '近期'}新鲜命中率</dt><dd>{hitRate(layer?.cache_hit_ratio)}</dd></div>
          {Object.entries(counters).map(([key, label]) => <div key={key}><dt>{label}</dt>
            <dd>{layer?.counters?.['total.num.' + key]?.toLocaleString() ?? '—'}</dd></div>)}
          {Object.entries(layer?.counters ?? {}).filter(([key]) => key.startsWith('mem.cache.')).map(([key, value]) =>
            <div key={key}><dt>{memoryNames[key.slice(10)] ?? '缓存内存'}</dt><dd>{bytes(value)}</dd></div>)}
        </dl>
        {layer && !layer.available && <p className="suite-muted">{layer.error ?? '未采集'}</p>}
      </Section>;
    })}</div>
    <SuiteMaintenance caps={caps} runtime={runtime} mode="cache" />
  </div>;
}
