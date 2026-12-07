import { ProgressBar } from '../components/ui';
import { Database } from 'lucide-react';
import { useSuite } from '../suiteContext';
import { bytes, when } from '../suiteApi';
import { Section, Notice, Offline } from '../components/SuiteUI';
import SuiteMaintenance from '../components/SuiteMaintenance';
import './SuitePage.css';
export default function SuiteCache() {
  const { caps, runtime, paused, runtimeStale } = useSuite();
  if (!caps) return <Offline />;
  const info = runtime?.redis?.info;
  const memoryNames: Record<string,string> = { message: '消息缓存', rrset: '资源记录集缓存', dnscrypt_shared_secret: 'DNSCrypt 共享密钥缓存', dnscrypt_nonce: 'DNSCrypt 随机数缓存' };
  const keys = (db: string) => { const value = info?.[db]; return value && typeof value === 'object' && 'keys' in value ? String(value.keys) : '—'; };
  return <div className="suite-page"><div className="suite-local-links">{caps.permissions.configure && <a href="#/ttl">编辑 TTL 规则</a>}</div><p className="suite-muted">更新于 {when(runtime?.sampled_at)}</p>{(paused || runtimeStale) && <Notice>历史快照 · {paused ? '自动刷新已暂停' : '数据过期'}</Notice>}
    <Section title="Redis" subtitle="共享缓存" icon={Database}><dl className="suite-kpi-list"><div><dt>已用内存</dt><dd>{bytes(info?.used_memory)}</dd></div><div><dt>内存上限</dt><dd>{info?.maxmemory === 0 ? '未设置 Redis 上限' : bytes(info?.maxmemory)}</dd></div><div><dt>数据库 0 键数</dt><dd>{keys('db0')}</dd></div><div><dt>数据库 1 键数</dt><dd>{keys('db1')}</dd></div><div><dt>淘汰计数</dt><dd>{typeof info?.evicted_keys === 'number' ? info.evicted_keys : '—'}</dd></div></dl>{typeof info?.maxmemory === 'number' && info.maxmemory > 0 && typeof info.used_memory === 'number' && <div className="redis-memory"><div><strong>Redis 内存占用</strong><span>{bytes(info.used_memory)} / {bytes(info.maxmemory)} · {(100 * info.used_memory / info.maxmemory).toFixed(1)}%</span></div><ProgressBar label="Redis 内存占用" value={info.used_memory} max={info.maxmemory} /></div>}{runtime?.redis?.error && <Notice tone="warning">{runtime.redis.error}</Notice>}</Section>
    <div className="cache-layers">{(['recursive', 'forward'] as const).map((name) => { const layer = runtime?.layers[name]; return <Section key={name} title={name === 'recursive' ? 'unbound-raw' : 'unbound-forward'} subtitle="Unbound 缓存 · 与 Redis 分列" icon={Database}><dl className="suite-kpi-list"><div><dt>缓存命中率</dt><dd>{layer?.cache_hit_ratio == null ? '—' : `${(layer.cache_hit_ratio * 100).toFixed(1)}%`}</dd></div>{Object.entries(layer?.counters ?? {}).filter(([key]) => key.startsWith('mem.cache.')).map(([key, value]) => <div key={key}><dt>{memoryNames[key.slice(10)] ?? '缓存内存'} <small><code>{key}</code></small></dt><dd>{bytes(value)}</dd></div>)}</dl>{layer && !layer.available && <p className="suite-muted">{layer.error ?? '未采集'}</p>}</Section>; })}</div>
    {caps.permissions.maintain ? <SuiteMaintenance caps={caps} runtime={runtime} mode="cache" /> : <Section title="RDB 持久化" icon={Database}><dl className="suite-kpi-list"><div><dt>大小</dt><dd>{bytes(runtime?.persistence?.rdb_bytes)}</dd></div><div><dt>最近保存</dt><dd>{when(runtime?.persistence?.last_save_time)}</dd></div><div><dt>结果</dt><dd>{runtime?.persistence?.last_save_status ?? '—'}</dd></div></dl></Section>}
  </div>;
}
