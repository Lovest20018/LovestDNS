export type Page = 'cache' | 'dashboard' | 'diagnostics' | 'config' | 'env' | 'lists' | 'ttl' | 'advanced' | 'filter' | 'system' | 'deploy';
export const PATHS: Record<Page, string> = {
  cache: '/cache', config: '/config', dashboard: '/', diagnostics: '/diagnostics',
  env: '/env', lists: '/lists', ttl: '/ttl', advanced: '/advanced', filter: '/filter', system: '/system', deploy: '/deploy',
};
export const TITLES: Record<Page, string> = {
  cache: '缓存与快照', config: '配置状态与应用', dashboard: '概览', diagnostics: '查询与诊断',
  env: '运行参数', lists: '域名分流', ttl: 'TTL 规则', advanced: '高级配置文件', filter: '广告过滤', system: '维护', deploy: '系统设置',
};
export const INSTANCE_SETTINGS = [
  { tab: 'service', label: '服务信息' },
  { tab: 'updates', label: '软件更新', maintain: true },
  { tab: 'external', label: '外部接入', configure: true },
  { tab: 'gateway', label: '网关联动', configure: true },
  { tab: 'devices', label: '来源设备', configure: true },
];

const SECTION_TABS: Partial<Record<Page, string[]>> = {
  diagnostics: ['records', 'query', 'compare', 'gateway', 'device'],
  filter: ['records', 'rules', 'allow'],
  system: ['status', 'logs', 'history', 'tasks'],
  deploy: INSTANCE_SETTINGS.map(item => item.tab),
  cache: ['cache'], env: ['runtime'], config: ['', 'apply', 'changes'],
};

export function routeFromHash(hash: string) {
  const [path = '/', query] = hash.replace(/^#/, '').split('?');
  const params = new URLSearchParams(query);
  let page = (Object.entries(PATHS).find(([, value]) => value === (path || '/'))?.[0] as Page | undefined) ?? 'dashboard';
  let tab = params.get('tab') ?? '';
  let canonical = '';
  if (path === '/settings' || path === '/deploy') {
    page = path === '/settings' && tab === 'runtime' ? 'env' : 'deploy';
    if (tab === 'external' && params.get('section') === 'gateway') {
      tab = 'gateway';
      params.set('tab', tab);
      params.delete('section');
      canonical = `#/settings?${params}`;
    }
    if (!INSTANCE_SETTINGS.some((item) => item.tab === tab) && page === 'deploy') tab = 'service';
  }
  if (path === '/gateway') {
    page = 'diagnostics';
    tab = 'gateway';
    params.set('tab', 'gateway');
    canonical = `#/diagnostics?${params}`;
  }
  if (path === '/system' && tab === 'updates' && !params.has('component')) {
    page = 'deploy';
    canonical = `#/settings?${params}`;
  }
  if (path === '/system' && tab === 'apply' && !params.has('component')) page = 'config';
  if (['/system', '/status', '/monitoring', '/cache'].includes(path) && page !== 'deploy' && page !== 'config') {
    tab = params.has('component') ? 'logs' : path === '/cache' ? 'cache' : tab;
    page = tab === 'cache' ? 'cache' : 'system';
  }
  const allowed = SECTION_TABS[page] ?? [];
  if (!allowed.includes(tab)) tab = page === 'diagnostics' && params.has('domain') ? 'query' : allowed[0] ?? '';
  return { page, tab, file: params.get('file'), canonical };
}

function titleFor(labels: Record<string, string>, tab: string, fallback: string) {
  return Object.hasOwn(labels, tab) && typeof labels[tab] === 'string' ? labels[tab] : fallback;
}

export function sectionTitle(page: Page, tab: string) {
  if (page === 'deploy') return INSTANCE_SETTINGS.find((item) => item.tab === tab)?.label ?? '服务信息';
  if (page === 'system') return tab === 'logs' ? '组件日志' : tab === 'history' ? '配置历史' : '运行状态';
  if (page === 'diagnostics') return titleFor({ gateway: '网关观测', records: '查询记录', compare: '链路对照' }, tab, '主动查询');
  if (page === 'filter') return titleFor({ rules: '订阅与规则', allow: '放行列表' }, tab, '拦截记录');
  return TITLES[page];
}
