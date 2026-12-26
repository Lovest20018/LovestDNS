import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react';
import type { LucideIcon } from 'lucide-react';
import {
  Activity, ChevronDown, ChevronRight, FileCog, HeartPulse, KeyRound,
  LogOut, Menu, PanelLeftClose, PanelLeftOpen, Monitor, Moon, Network, Pause, Play, RefreshCw, ScrollText, SlidersHorizontal, Shield, Sun, X,
} from 'lucide-react';
import { useFilterView } from './filterContext';
import { FilterProvider } from './FilterProvider';
import BrowserLogin from './components/BrowserLogin';
import ReauthDialog from './components/ReauthDialog';
import FeedbackLayer from './components/FeedbackLayer';
import { showToast } from './feedback';
import SuiteProvider from './SuiteProvider';
import MaintenanceProvider from './MaintenanceProvider';
import UpdateNetworkProvider from './UpdateNetworkProvider';
import { isActiveTask, useMaintenance } from './maintenanceContext';
import { useSuite, useSuiteConfig } from './suiteContext';
import { browserAuth, errorText, setBrowserCsrf } from './suiteApi';
import type { BrowserSession } from './suiteApi';
import PageTabs from './components/PageTabs';
import { PageHeader, Segmented } from './components/ui';
import { Status, Offline } from './components/SuiteUI';
import { confirmDiscard, useUnsavedChanges } from './unsaved';
import { clearFileDrafts } from './fileDrafts';
import { useMediaQuery } from './useMediaQuery';
import { clearMaintenanceRequests } from './maintenanceRequests';
import PageBoundary from './components/PageBoundary';
import { clearDiagnosticRoutes } from './useDiagnosticRoute';
import { clearSourceDevices } from './sourceDevices';
import { domainListForFile, domainListLabel } from './domainLists';

import { routeFromHash, sectionTitle, TITLES, PATHS, INSTANCE_SETTINGS } from './shellRoute';
import type { Page } from './shellRoute';
const LOADERS = {
  cache: () => import('./pages/SuiteCache'), dashboard: () => import('./pages/SuiteDashboard'), diagnostics: () => import('./pages/SuiteDiagnostics'),
  config: () => import('./pages/SuiteConfig'), system: () => import('./pages/SuiteSystem'), deploy: () => import('./pages/SuiteDeploy'),
  env: () => import('./pages/EnvConfigPage'), lists: () => import('./pages/DomainListPage'), ttl: () => import('./pages/TtlRulesPage'), advanced: () => import('./pages/AdvancedConfigPage'),
  filter: () => import('./pages/SuiteFiltering'),
};
const COMPONENTS = {
  cache: lazy(LOADERS.cache), dashboard: lazy(LOADERS.dashboard), diagnostics: lazy(LOADERS.diagnostics), config: lazy(LOADERS.config),
  system: lazy(LOADERS.system), deploy: lazy(LOADERS.deploy), env: lazy(LOADERS.env),
  lists: lazy(LOADERS.lists), ttl: lazy(LOADERS.ttl), advanced: lazy(LOADERS.advanced), filter: lazy(LOADERS.filter),
};
function retryPage(page: Page) { COMPONENTS[page] = lazy(LOADERS[page]); }
const NAV: { title: string; configure?: boolean; items: { key: Page; icon: LucideIcon }[] }[] = [
  { title: '运行观测', items: [{ key: 'dashboard', icon: Activity }, { key: 'diagnostics', icon: HeartPulse }] },
  { title: '解析策略', configure: true, items: [{ key: 'filter', icon: Shield }, { key: 'lists', icon: FileCog }, { key: 'env', icon: SlidersHorizontal }] },
  { title: '运维与系统', items: [{ key: 'system', icon: ScrollText }, { key: 'deploy', icon: Network }] },
];
function navPage(page: Page): Page {
  if (page === 'cache') return 'system';
  return ['config', 'ttl', 'env', 'advanced'].includes(page) ? 'env' : page;
}

const DNS_SETTINGS = [
  { page: 'env', href: '#/settings?tab=runtime', label: TITLES.env },
  { page: 'config', href: '#/config', label: TITLES.config },
  { page: 'ttl', href: '#/ttl', label: TITLES.ttl },
  { page: 'advanced', href: '#/advanced', label: TITLES.advanced },
];
function replaceHash(hash: string) {
  if (location.hash !== hash) history.replaceState(history.state, '', hash);
}

type Theme = 'light' | 'dark' | 'system';
const THEMES = {
  system: { icon: Monitor, label: '跟随系统', next: 'light' },
  light: { icon: Sun, label: '明亮', next: 'dark' },
  dark: { icon: Moon, label: '深色', next: 'system' },
} as const;

function Console(props: Parameters<typeof Shell>[0]) {
  const { caps } = useSuiteConfig();
  const maintain = !!caps;
  return <MaintenanceProvider key={`${caps?.instance_id}-${maintain}`} instance={caps?.instance_id} allowed={maintain}>
    <FilterProvider key={`${caps?.instance_id}`}><UpdateNetworkProvider><Shell {...props} /></UpdateNetworkProvider></FilterProvider>
  </MaintenanceProvider>;
}

function InstanceLink() {
  const { caps, error, loading } = useSuite();
  const { tasks } = useMaintenance();
  const active = tasks.some(isActiveTask);
  return <a href="#/status" className="suite-instance" aria-label={`当前 DNS：${caps?.name ?? 'LovestDNS'}`}><div className="suite-instance-icon"><Network size={17} /></div><div><small>当前 DNS</small><strong title={caps?.name ?? 'LovestDNS'}>{caps?.name ?? 'LovestDNS'}</strong></div><Status value={error || active ? 'warning' : loading || !caps ? 'neutral' : 'good'} label={error ? '失联' : active ? '维护中' : loading ? '连接中' : caps ? '原生' : '等待连接'} /></a>;
}

function RefreshControls() {
  const { paused, setPaused, refreshing, refresh } = useSuite();
  return <div className="suite-instance-refresh" role="group" aria-label="实例状态刷新">
    <button className="suite-refresh" onClick={() => void refresh()} disabled={refreshing} aria-busy={refreshing}
      aria-label="刷新状态" title="刷新服务运行状态采样">
      <RefreshCw size={16} className={refreshing ? 'spin' : ''} aria-hidden="true" /><span>状态刷新</span>
    </button>
    <button className="suite-refresh suite-refresh-toggle" onClick={() => setPaused(!paused)}
      aria-label={paused ? '恢复自动刷新' : '暂停自动刷新'} title={paused ? '恢复自动刷新' : '暂停自动刷新'}>
      {paused ? <Play size={16} /> : <Pause size={16} />}
    </button>
  </div>;
}

function RuntimeWarning() {
  const { error, runtimeError } = useSuite();
  const { tasks } = useMaintenance();
  if (!runtimeError || error || tasks.some(isActiveTask)) return null;
  return <div className="suite-global-warning"><Activity size={16} /><span>运行状态读取暂不可用。{runtimeError}</span></div>;
}

function FilterDraftBadge() {
  return useFilterView().state?.draft ? <small>待复核</small> : null;
}

function Shell({ theme, setTheme, onLogout, onPassword, actionError, reauthRequired, onReauth }: { theme: Theme; setTheme: (value: Theme) => void; onLogout: () => void; onPassword: () => void; actionError: string; reauthRequired: boolean; onReauth: () => void }) {
  const { caps, error, paused, refresh } = useSuiteConfig();
  const [hash, setHash] = useState(() => location.hash);
  const { page, tab, file, canonical } = routeFromHash(hash);
  const title = sectionTitle(page, tab);
  const primaryPage = navPage(page);
  const domainList = page === 'lists' && caps ? domainListForFile(file) : undefined;
  const breadcrumbTitle = domainList ? domainListLabel(domainList) : title;
  const { icon: ThemeIcon, label: themeLabel, next: nextTheme } = THEMES[theme];
  const heading = useRef<HTMLHeadingElement>(null);
  const primaryTitle = primaryPage === 'env' ? '解析配置' : TITLES[primaryPage];
  const focusHeading = useRef(false);
  const account = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    const menu = account.current;
    if (!menu) return;
    const onPointerDown = (event: PointerEvent) => {
      if (menu.open && !event.composedPath().includes(menu)) menu.open = false;
    };
    const onEscape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || !menu.open) return;
      event.preventDefault();
      menu.querySelector('summary')?.focus();
      menu.open = false;
    };
    document.addEventListener('pointerdown', onPointerDown);
    document.addEventListener('keydown', onEscape);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown);
      document.removeEventListener('keydown', onEscape);
    };
  }, []);
  useEffect(() => {
    if (!hash) replaceHash('#/');
    if (canonical) {
      replaceHash(canonical);
      window.dispatchEvent(new HashChangeEvent('hashchange'));
    }
  }, [canonical, hash]);

  const [collapsed, setCollapsed] = useState(() => {
    try { return localStorage.getItem('lovestdns-sidebar-collapsed') === 'true'; } catch { return false; }
  });
  function toggleSidebar() {
    setCollapsed(!collapsed);
    try { localStorage.setItem('lovestdns-sidebar-collapsed', String(!collapsed)); } catch { /* Storage may be unavailable. */ }
  }
  const [mobileOpen, setMobileOpen] = useState(false);
  const narrow = useMediaQuery('(max-width:900px)');
  if (!narrow && mobileOpen) setMobileOpen(false);
  useEffect(() => {
    if (!mobileOpen && focusHeading.current) {
      heading.current?.focus({ preventScroll: true });
      focusHeading.current = false;
    }
  }, [mobileOpen]);
  const [pageAttempt, setPageAttempt] = useState(0);
  const Active = COMPONENTS[page];
  const sidebar = useRef<HTMLElement>(null);
  const menuButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!mobileOpen) return;
    const previous = document.activeElement as HTMLElement | null;
    const opener = menuButton.current;
    sidebar.current?.querySelector<HTMLElement>('.suite-mobile-close')?.focus();
    const keydown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') { event.preventDefault(); setMobileOpen(false); }
      if (event.key !== 'Tab') return;
      const items = Array.from(sidebar.current?.querySelectorAll<HTMLElement>('a[href], button:enabled') ?? []).filter((item) => item.offsetParent !== null);
      const first = items[0], last = items[items.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
    };
    document.addEventListener('keydown', keydown);
    return () => { document.removeEventListener('keydown', keydown); if (!focusHeading.current) (opener ?? previous)?.focus(); };
  }, [mobileOpen]);
  useEffect(() => {
    const sync = (event: HashChangeEvent) => {
      setHash(location.hash);
      setMobileOpen(false);
      if (account.current) account.current.open = false;
      const section = (url: string) => {
        const { page, tab } = routeFromHash(url.slice(url.indexOf('#')));
        return `${page}:${tab}`;
      };
      if (event.oldURL && section(event.oldURL) !== section(event.newURL)) window.scrollTo(0, 0);
    };
    window.addEventListener('hashchange', sync);
    return () => window.removeEventListener('hashchange', sync);
  }, []);
  return <div className={`suite-app${collapsed && !narrow ? ' is-collapsed' : ''}`}>
    <div className={`suite-sidebar-backdrop ${mobileOpen ? 'is-open' : ''}`} onClick={() => setMobileOpen(false)} />
    <aside inert={narrow && !mobileOpen} role={mobileOpen ? 'dialog' : undefined} aria-modal={mobileOpen || undefined}
      ref={sidebar} id="suite-navigation" aria-label="主导航" className={`suite-sidebar ${mobileOpen ? 'is-open' : ''}`}
      onClick={(event) => {
        if (!mobileOpen || !(event.target instanceof Element && event.target.closest('a')) || event.defaultPrevented) return;
        focusHeading.current = true;
        window.scrollTo(0, 0);
        setMobileOpen(false);
      }}>
      <a href="#/" aria-label="LovestDNS 概览" className="suite-brand"><img className="suite-brand-mark" src="/lovestdns-icon.svg" alt="" /><div><strong>LovestDNS</strong><span>{caps ? '原生 DNS 控制台' : 'DNS 控制台'}</span></div></a>
      <button className="suite-mobile-close" onClick={() => setMobileOpen(false)} aria-label="关闭导航"><X size={18} /></button>
      <InstanceLink />
      <nav className="suite-nav">
        {NAV.map(group => group.configure && !caps ? null : <div className="suite-nav-group" key={group.title}>
          <h2>{group.title}</h2>
          {group.items.map(({ key, icon: Icon }) => {
            if (key === 'filter' && !(caps?.features.dns_filter)) return null;
            const active = primaryPage === key;
            const label = key === 'env' ? '解析配置' : TITLES[key];
            const href = key === 'deploy' ? '#/settings?tab=service' : key === 'env' ? '#/settings?tab=runtime' : `#${PATHS[key]}`;
            return <a key={key} href={href} title={label} aria-label={collapsed && !narrow ? label : undefined}
              aria-current={active ? 'page' : undefined} className={active ? 'is-active' : ''}>
              <Icon size={17} /><span>{label}</span>
              {key === 'filter' && <FilterDraftBadge />}
              {active && <ChevronRight size={14} />}
            </a>;
          })}
        </div>)}
      </nav>
      <div className="suite-sidebar-footer"><small>{caps ? '原生服务' : 'LovestDNS'} · {caps?.version?.replace('0.1.0-dev.lovestdns-native.', '') ?? '准备中'}</small>
        <Segmented label="外观模式" value={theme} onChange={setTheme} options={(Object.keys(THEMES) as Theme[]).map(value => {
          const { icon: Icon, label } = THEMES[value];
          return { value, title: label, label: <><Icon size={14} /><span>{label}</span></> };
        })} />
        <button type="button" className="suite-collapse" aria-controls="suite-navigation" aria-expanded={!collapsed}
          title={collapsed ? '展开侧栏' : '收起侧栏'} aria-label={collapsed ? '展开侧栏' : '收起侧栏'} onClick={toggleSidebar}>
          {collapsed ? <PanelLeftOpen size={16} /> : <PanelLeftClose size={16} />}<span>收起侧栏</span>
        </button>
      </div>
    </aside>
    <main className="suite-main" inert={mobileOpen}>
      <header className="suite-topbar">
        <button ref={menuButton} aria-controls="suite-navigation" aria-expanded={mobileOpen} className="suite-mobile-menu"
          onClick={() => { if (account.current) account.current.open = false; setMobileOpen(true); }} aria-label="打开导航">
          <Menu size={19} aria-hidden="true" />
        </button>
        <div className="suite-breadcrumb">
          {breadcrumbTitle !== primaryTitle && <><span>{primaryTitle}</span><ChevronRight size={14} /></>}
          <strong>{breadcrumbTitle}</strong>
        </div>
        <div className="suite-top-actions">
          {(narrow || collapsed) && <button className="suite-icon-button" onClick={() => setTheme(nextTheme)}
            aria-label={`主题：${themeLabel}，点击切换`} title={`主题：${themeLabel}`}>
            <ThemeIcon size={17} aria-hidden="true" />
          </button>}
          <RefreshControls />
          <details className="suite-account" ref={account}>
            <summary aria-label="账户"><KeyRound size={16} aria-hidden="true" /><span>账户</span><ChevronDown size={14} className="suite-account-caret" aria-hidden="true" /></summary>
            <div className="suite-account-menu">
              <button className="btn btn-secondary btn-sm" onClick={onPassword}><KeyRound size={15} />修改管理员密码</button>
              <button className="btn btn-secondary btn-sm" onClick={onLogout}><LogOut size={15} />退出登录</button>
            </div>
          </details>
        </div>
      </header>
      <section className="suite-content"><div className="suite-content-inner">
        <PageHeader headingRef={heading} title={primaryTitle} />
        {reauthRequired && <div className="suite-global-error" role="status"><KeyRound size={16} /><div><strong>登录已失效，未保存的编辑草稿已保留</strong><p>重新验证管理员密码即可恢复操作，无需离开当前页面。</p></div><button className="btn btn-primary btn-sm" onClick={onReauth}>重新登录</button></div>}
        {(error || actionError) && !reauthRequired && <div className="suite-global-error"><HeartPulse size={16} /><div><strong>{error ? '连接暂时中断，草稿已保留' : '操作未完成'}</strong><p>{error || actionError}</p></div><button className="btn btn-secondary btn-sm" onClick={() => error ? void refresh() : onLogout()}>重试</button></div>}
        {page !== 'dashboard' && <RuntimeWarning />}
        {paused && <div className="suite-refresh-paused" role="status"><div><strong>自动刷新已暂停</strong><p>页面保留上次结果。进行中的维护任务会继续跟踪，DNS 查询记录沿用当前开关。</p></div></div>}
        {primaryPage === 'system' && caps && <PageTabs label="维护分区">
          {[['status', '运行状态'], ['logs', '组件日志'], ['cache', '缓存与快照'], ['history', '配置历史']].map(([key, label]) => <a key={key} href={`#/system?tab=${key}`} aria-current={(page === 'cache' ? 'cache' : ['logs', 'history'].includes(tab) ? tab : 'status') === key ? 'page' : undefined}>{label}</a>)}
        </PageTabs>}
        {primaryPage === 'env' && caps && <PageTabs label="解析配置分区">
          {DNS_SETTINGS.map(item => <a key={item.page} href={item.href} aria-current={page === item.page ? 'page' : undefined}>{item.label}</a>)}
        </PageTabs>}
        {primaryPage === 'deploy' && caps && <PageTabs label="系统设置分区">
          {INSTANCE_SETTINGS.map(item => <a key={item.tab} href={`#/settings?tab=${item.tab}`} aria-current={tab === item.tab ? 'page' : undefined}>{item.label}</a>)}
        </PageTabs>}
        <div className="suite-page-body"><PageBoundary key={`${page}-${pageAttempt}`} onRetry={() => { retryPage(page); setPageAttempt((value) => value + 1); }}><Suspense fallback={<p role="status">正在加载页面…</p>}>
        {(['env', 'lists', 'ttl', 'advanced', 'filter'].includes(page) && !caps) || (page === 'filter' && !caps?.features.dns_filter)
          ? <Offline /> : <Active key={caps?.instance_id} />}
        </Suspense></PageBoundary></div>
        </div>
      </section>
    </main>
  </div>;
}

export default function App() {
  useUnsavedChanges(false);
  const [session, setSession] = useState<BrowserSession | null>(null);
  const [loading, setLoading] = useState(true);
  const [authError, setAuthError] = useState('');
  const [actionError, setActionError] = useState('');
  const [changing, setChanging] = useState(false);
  const [reauthRequired, setReauthRequired] = useState(false);
  const [reauthOpen, setReauthOpen] = useState(false);
  const [theme, setTheme] = useState<Theme>(() => {
    try { const saved = localStorage.getItem('lovestdns-theme') ?? localStorage.getItem('paopaodns-theme'); return saved === 'dark' || saved === 'light' ? saved : 'system'; } catch { return 'system'; }
  });
  const prefersDark = useMediaQuery('(prefers-color-scheme: dark)');
  const checkSession = useCallback(async () => {
    try { const value = await browserAuth('session'); setSession(value); setAuthError(''); }
    catch (e) { setSession(null); setAuthError(errorText(e)); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => {
    // Browser credentials now live only in an HttpOnly cookie.
    try { localStorage.removeItem('paopaodns-token'); } catch { /* Storage may be unavailable. */ }
    let cancelled = false;
    void browserAuth('session').then((value) => { if (!cancelled) { setSession(value); setAuthError(''); } })
      .catch((e) => { if (!cancelled) { setSession(null); setAuthError(errorText(e)); } })
      .finally(() => { if (!cancelled) setLoading(false); });
    const expired = () => {
      setBrowserCsrf('');
      setSession(prev => {
        if (prev?.authenticated) {
          setReauthRequired(true);
          setReauthOpen(true);
          return prev;
        }
        clearDiagnosticRoutes(); clearSourceDevices();
        setChanging(false); setLoading(true); void checkSession();
        return null;
      });
    };
    window.addEventListener('lovestdns-auth-expired', expired);
    return () => { cancelled = true; window.removeEventListener('lovestdns-auth-expired', expired); };
  }, [checkSession]);
  useEffect(() => {
    document.documentElement.dataset.theme = theme === 'system' ? prefersDark ? 'dark' : 'light' : theme;
  }, [theme, prefersDark]);
  useEffect(() => {
    try { localStorage.setItem('lovestdns-theme', theme); localStorage.removeItem('paopaodns-theme'); } catch { /* Storage may be unavailable. */ }
  }, [theme]);
  const logout = async () => {
    if (!confirmDiscard()) return;
    setActionError('');
    try { const value = await browserAuth('logout', {}); clearFileDrafts(); clearMaintenanceRequests(); clearDiagnosticRoutes(); clearSourceDevices(); setReauthRequired(false); setReauthOpen(false); setSession(value); setChanging(false); }
    catch (e) { setActionError(errorText(e)); }
  };
  if (!session?.authenticated || session.must_change_password || changing) return <><BrowserLogin key={changing || session?.must_change_password ? 'password' : 'login'} session={session} loading={loading} error={authError} changePassword={changing} onAuthenticated={(value) => { setSession(value); setChanging(false); setReauthRequired(false); setReauthOpen(false); setActionError(''); }} onCancel={() => setChanging(false)} onRetry={() => { setLoading(true); void checkSession(); }} /><FeedbackLayer /></>;
  return <SuiteProvider><Console theme={theme} setTheme={setTheme} onLogout={() => void logout()} onPassword={() => { if (confirmDiscard()) setChanging(true); }} actionError={actionError} reauthRequired={reauthRequired} onReauth={() => setReauthOpen(true)} />{reauthOpen && <ReauthDialog onAuthenticated={(value) => {
    setSession(value); setReauthRequired(false); setReauthOpen(false); setActionError('');
    if (!value.must_change_password) {
      window.dispatchEvent(new Event('lovestdns-auth-restored'));
      showToast('已重新登录，页面与非敏感草稿已保留。', { tone: 'success' });
    }
  }} onDismiss={() => setReauthOpen(false)} />}<FeedbackLayer /></SuiteProvider>;
}
