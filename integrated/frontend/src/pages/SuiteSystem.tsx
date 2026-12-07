import { useCallback, useEffect, useRef, useState } from 'react';
import { copyTextFromPage } from '../copyText';
import { useToast } from '../useToast';
import { ScrollText } from 'lucide-react';
import { useSuite, useSuiteConfig } from '../suiteContext';
import { suiteFetch, errorText } from '../suiteApi';
import RuntimeStatus from '../components/RuntimeStatus';
import SuiteHistory from '../components/SuiteHistory';
import SuiteMaintenance from '../components/SuiteMaintenance';
import { Empty, Notice, Permission, Section } from '../components/SuiteUI';
import './SuitePage.css';

const COMPONENTS = ['bootstrap', 'mosdns', 'unbound-raw', 'unbound-forward', 'redis', 'dnscrypt', 'dnscrypt-socks', 'watcher', 'manager', 'observer', 'query-recorder', 'cron', 'updater'];
function componentFromHash() {
  const value = new URLSearchParams(window.location.hash.split('?')[1]).get('component');
  return value && COMPONENTS.includes(value) ? value : COMPONENTS[0];
}
function tabFromHash() {
  const params = new URLSearchParams(window.location.hash.split('?')[1]);
  if (params.has('component') || params.get('tab') === 'logs') return 'logs';
  if (params.get('tab') === 'history') return 'history';
  return 'status';
}
export default function SuiteSystem() {
  const { caps } = useSuiteConfig();
  const [tab, setTab] = useState(tabFromHash);
  const [component, setComponent] = useState(componentFromHash);
  const [logs, setLogs] = useState<string[] | null>(null);
  const [keyword, setKeyword] = useState('');
  const { showToast, ToastComponent } = useToast();
  const needle = keyword.trim().toLowerCase();
  const matches = logs?.filter(line => line.toLowerCase().includes(needle));
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const request = useRef<AbortController | null>(null);
  const changeComponent = useCallback((value: string) => {
    request.current?.abort(); setComponent(value); setLogs(null); setKeyword(''); setError('');
  }, []);
  useEffect(() => {
    const sync = () => {
      if (!['#/system', '#/status', '#/monitoring'].includes(window.location.hash.split('?')[0])) return;
      setTab(tabFromHash());
      const value = componentFromHash();
      if (value !== component) changeComponent(value);
    };
    window.addEventListener('hashchange', sync);
    return () => window.removeEventListener('hashchange', sync);
  }, [component, changeComponent]);
  const loadLogs = useCallback(async () => {
    request.current?.abort();
    const abort = new AbortController(); request.current = abort;
    const signal = abort.signal;
    setError(''); setBusy(true);
    try {
      const result = await suiteFetch<{ lines: string[]; error?: string }>(`/api/v1/core-logs/${component}`, { signal });
      if (!signal.aborted) {
        setError(result.error ?? '');
        setLogs(result.error ? null : result.lines);
        if (new URLSearchParams(window.location.hash.split('?')[1]).has('component')) requestAnimationFrame(() => document.getElementById('component-logs')?.scrollIntoView({ block: 'start' }));
      }
    }
    catch (e) { if (!signal.aborted) setError(errorText(e)); }
    finally { if (!signal.aborted) setBusy(false); }
  }, [component]);
  const allowed = caps?.permissions.maintain;
  useEffect(() => {
    if (!allowed || tab !== 'logs') return;
    const timer = setTimeout(() => void loadLogs(), 0);
    return () => { clearTimeout(timer); request.current?.abort(); };
  }, [allowed, loadLogs, tab]);
  if (!caps) return <Empty title="等待 DNS 实例连接">连接后可查看维护任务和组件日志。</Empty>;
  return <div className="suite-page">
    {tab === 'status' ? <RuntimeStatus tasks={allowed && <MaintenanceTasks caps={caps} />} /> : <Permission allowed={caps.permissions.maintain} kind="maintain">
    {tab === 'history' && <SuiteHistory />}
    {tab === 'logs' && <div id="component-logs"><Section title="日志读取与筛选" subtitle="最近 200 行，后端会脱敏 Token 和敏感环境变量" icon={ScrollText}>
      <div className="log-controls"><label>组件<select aria-label="日志组件" className="form-select" disabled={busy} value={component} onChange={(e) => { window.location.hash = `#/system?component=${encodeURIComponent(e.target.value)}`; }}>{COMPONENTS.map((name) => <option key={name}>{name}</option>)}</select></label>
        <label>筛选日志<input type="search" className="form-input" value={keyword} placeholder="输入关键词" onChange={event => setKeyword(event.target.value)} /></label>
        {keyword && <button className="btn btn-ghost" onClick={() => setKeyword('')}>清除</button>}
        <button className="btn btn-secondary" disabled={!matches?.length} onClick={async () => showToast(await copyTextFromPage((matches ?? []).join('\n')) ? '已复制当前显示的日志' : '请选中日志后手动复制')}>复制日志</button>
        <button className="btn btn-secondary" disabled={busy} onClick={() => void loadLogs()}><ScrollText size={16} />{busy ? '读取中…' : '读取日志'}</button></div>
      {error && <Notice tone="error">{error}</Notice>}{matches && <><p className="suite-note" role="status">{keyword ? `命中 ${matches.length} / ${logs?.length} 行` : `${matches.length} 行日志`}</p>
        <pre className="suite-log">{matches.length ? matches.join('\n') : needle ? '没有匹配行' : '暂无日志'}</pre></>}{ToastComponent}
    </Section></div>}
  </Permission>}<div className="suite-local-links suite-maintenance-links"><a href="#/deploy">服务信息与主机命令</a>{caps.permissions.configure && <a href="#/config?tab=changes">查看配置差异</a>}</div></div>;
}

function MaintenanceTasks(props: Parameters<typeof SuiteMaintenance>[0]) {
  const { runtime } = useSuite();
  const region = useRef<HTMLElement>(null);
  useEffect(() => {
    const focus = () => {
      if (new URLSearchParams(location.hash.split('?')[1]).get('tab') !== 'tasks') return;
      region.current?.focus({ preventScroll: true });
      region.current?.scrollIntoView({ block: 'start' });
    };
    const frame = requestAnimationFrame(focus);
    window.addEventListener('hashchange', focus);
    return () => { cancelAnimationFrame(frame); window.removeEventListener('hashchange', focus); };
  }, []);
  return <section id="maintenance-tasks" ref={region} tabIndex={-1} aria-label="维护任务"><SuiteMaintenance {...props} runtime={runtime} /></section>;
}
