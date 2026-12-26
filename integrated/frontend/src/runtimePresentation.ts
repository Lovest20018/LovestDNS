import type { RuntimeSnapshot } from './suiteApi';

type Process = RuntimeSnapshot['components'][string];
type Tone = 'good' | 'warning' | 'error' | 'neutral';
const COMPONENTS: Record<string, [string, string]> = {
  'query-recorder': ['查询记录采集', '记录入口请求及其应答和过滤判定'],
  mosdns: ['DNS 分流', '接收设备的 DNS 查询，按规则选择解析方式'],
  'unbound-raw': ['递归解析', '向 DNS 系统逐级查找域名，并缓存结果'],
  'unbound-forward': ['转发解析', '把指定查询交给配置的上游 DNS，并缓存结果'],
  redis: ['共享缓存', '保存已查到的结果，供后续查询重复使用'],
  dnscrypt: ['加密上游', '通过加密连接向上游 DNS 查询'],
  'dnscrypt-socks': ['代理通道', '按配置通过代理连接加密 DNS'],
  watcher: ['规则自动加载', '关注规则文件变化，触发对应的加载操作'],
  observer: ['状态采集', '读取组件、查询量和缓存指标，供本页展示'],
  manager: ['配置任务', '执行网页提交的应用配置、重启和缓存保存任务'],
  web: ['管理网页', '提供当前的网页和管理接口'],
  cron: ['定时更新', '按设定周期安排规则数据更新'],
  updater: ['本次数据更新', '本次规则数据下载任务；失败时可查看维护日志'],
  bootstrap: ['启动准备', '生成运行配置并启动 DNS 组件，完成后会退出'],
};

export function componentTitle(name: string) {
  return Object.hasOwn(COMPONENTS, name) ? COMPONENTS[name][0] : name;
}

export function componentLabel(name: string) {
  if (!Object.hasOwn(COMPONENTS, name)) return name;
  return `${COMPONENTS[name][0]}（${name === 'redis' ? 'Redis' : name === 'mosdns' ? 'MosDNS' : name}）`;
}

export function snapshotLabel(status?: string | null) {
  return status === 'ok' ? '保存成功' : status === 'err' ? '保存失败' : status || '未采集';
}

export function componentSummary(name: string, process: Process, socksEnabled?: boolean | null): { label: string; description: string; status: string; tone: Tone } {
  const description = COMPONENTS[name]?.[1] ?? '暂无组件说明';
  const label = componentLabel(name);
  const state = process.statename;
  if (state === 'RUNNING') return { label, description, status: name === 'updater' ? '正在检查更新' : '运行中', tone: 'good' };
  if (state === 'EXITED' && process.exitstatus === 0 && ['bootstrap', 'updater'].includes(name)) return { label, description, status: name === 'bootstrap' ? '准备完成' : '本次更新已完成', tone: 'good' };
  if (state === 'EXITED') return { label, description, status: name === 'updater' ? '本次更新未完成' : process.exitstatus ? '异常退出' : '已结束', tone: process.exitstatus ? 'warning' : 'neutral' };
  if (name === 'dnscrypt-socks' && socksEnabled === false && state === 'STOPPED' && !process.pid && !process.exitstatus) {
    return { label, description, status: '未启用', tone: 'neutral' };
  }
  if (state === 'STOPPED') return { label, description, status: name === 'updater' ? '当前无更新任务' : '已停止', tone: 'neutral' };
  if (['STARTING', 'BACKOFF'].includes(state)) return { label, description, status: state === 'STARTING' ? '启动中' : '启动重试中', tone: 'warning' };
  if (state === 'STOPPING') return { label, description, status: '正在停止', tone: 'neutral' };
  return { label, description, status: state === 'FATAL' ? '启动失败' : state === 'UNKNOWN' ? '状态未知' : state, tone: 'error' };
}

export function cacheSaveSummary(redis?: RuntimeSnapshot['redis']): { value: string; detail: string } {
  if (!redis?.available) return { value: '暂未读取', detail: '等待缓存服务返回数据' };
  const info = redis.info ?? {};
  if (info.rdb_bgsave_in_progress === 1) return { value: '正在保存', detail: '后台写入磁盘，查询仍可继续' };
  if (info.rdb_last_bgsave_status === 'err') return { value: '上次保存失败', detail: '请到维护与日志查看磁盘或保存错误' };
  return { value: info.rdb_last_bgsave_status === 'ok' ? '上次保存成功' : '暂无保存结果', detail: `上次保存后 ${String(info.rdb_changes_since_last_save ?? '—')} 次数据变更；当前内存可能含未落盘内容` };
}

export const CORE = ['mosdns', 'unbound-raw', 'unbound-forward', 'dnscrypt', 'dnscrypt-socks', 'redis'];

export function cacheRates(layer?: RuntimeSnapshot['layers'][string]) {
  const fresh = layer?.available ? layer.cumulative_hit_ratio : null;
  const effective = layer?.available ? layer.effective_hit_ratio ?? fresh : null;
  const reuse = layer?.available ? layer.expired_reuse_ratio : null;
  return { fresh, effective, reuse };
}

export function hitRate(ratio?: number | null) {
  return ratio == null ? '—' : (100 * ratio).toFixed(1) + '%';
}

export function redisMetrics(redis?: RuntimeSnapshot['redis']) {
  const info = redis?.available ? redis.info : undefined;
  const hits = info?.keyspace_hits, misses = info?.keyspace_misses;
  const ratio = typeof hits === 'number' && typeof misses === 'number' && hits + misses > 0
    ? hits / (hits + misses) : null;
  // Redis INFO omits empty databases.
  const keys = (db: string) => {
    if (!info) return null;
    const value = info[db];
    if (value === undefined) return 0;
    return value && typeof value === 'object' && 'keys' in value && typeof value.keys === 'number' ? value.keys : null;
  };
  const db0 = keys('db0'), db1 = keys('db1');
  return { ratio, db0, db1, total: db0 === null || db1 === null ? null : db0 + db1,
    evicted: typeof info?.evicted_keys === 'number' ? info.evicted_keys : null };
}

export function runtimeWarnings(runtime: RuntimeSnapshot | null) {
  const items = [];
  const warning = runtime?.forward_listener_warning;
  if (warning) items.push({ id: 'forward', message: `unbound-forward 未监听 UDP 127.0.0.1:${warning.port}，MosDNS 可能无法转发。请检查 FORWARD_BIND_ADDRESS。`,
    href: '#/system?tab=logs&component=unbound-forward', label: '查看转发日志' });
  const names = runtime?.compatibility_templates;
  if (names?.length) items.push({ id: 'templates', message: `升级时保留了旧模板（${names.join('、')}）。${names.includes('redis.conf') ? '恢复默认设置前，先看看缓存空间是否够用。' : '可以先比较变化，再决定是否恢复默认设置。'}`,
    href: '#/system?tab=status#compatibility-templates', label: '查看处理建议' });
  return items;
}
