import { componentLabel } from '../runtimePresentation';
import { useCallback, useEffect, useRef, useState } from 'react';
import { copyTextFromPage } from '../copyText';
import { downloadText } from '../downloadText';
import { classifyLogLevel } from '../logLevel';
import { useToast } from '../useToast';
import { ArrowDown, Download, ScrollText } from 'lucide-react';
import { useSuite, useSuiteConfig } from '../suiteContext';
import { suiteFetch, errorText } from '../suiteApi';
import RuntimeStatus from '../components/RuntimeStatus';
import SuiteHistory from '../components/SuiteHistory';
import SuiteMaintenance from '../components/SuiteMaintenance';
import { Empty, Notice, Section } from '../components/SuiteUI';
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
  const [warningsOnly, setWarningsOnly] = useState(false);
  const needle = keyword.trim().toLowerCase();
  const matches = logs?.filter(line => line.toLowerCase().includes(needle) && (!warningsOnly || classifyLogLevel(line) !== 'info'));
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [atBottom, setAtBottom] = useState(true);
  const followRef = useRef(true);
  const request = useRef<AbortController | null>(null);
  const logRef = useRef<HTMLDivElement | null>(null);
  const scrollToBottom = useCallback(() => {
    const box = logRef.current;
    if (!box) return;
    box.scrollTop = box.scrollHeight;
    followRef.current = true;
    setAtBottom(true);
  }, []);
  useEffect(() => {
    if (tab !== 'logs' || !matches?.length) return;
    const frame = requestAnimationFrame(() => {
      const box = logRef.current;
      if (!box) return;
      if (followRef.current) {
        box.scrollTop = box.scrollHeight;
        setAtBottom(true);
      } else {
        const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 30;
        followRef.current = nearBottom;
        setAtBottom(nearBottom);
      }
    });
    return () => cancelAnimationFrame(frame);
  }, [tab, logs, keyword, warningsOnly, component, matches?.length]);
  const changeComponent = useCallback((value: string) => {
    request.current?.abort(); followRef.current = true; setAtBottom(true); setComponent(value); setLogs(null); setKeyword(''); setError('');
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
  const allowed = caps;
  useEffect(() => {
    if (!allowed || tab !== 'logs') return;
    const timer = setTimeout(() => void loadLogs(), 0);
    return () => { clearTimeout(timer); request.current?.abort(); };
  }, [allowed, loadLogs, tab]);
  if (!caps) return <Empty title="等待 DNS 实例连接">连接后可查看维护任务和组件日志。</Empty>;
  return <div className="suite-page">
    {tab === 'status' ? <RuntimeStatus tasks={<MaintenanceTasks caps={caps} />} /> : <>
    {tab === 'history' && <SuiteHistory />}
    {tab === 'logs' && <div id="component-logs"><Section title="日志读取与筛选" subtitle="最近 200 行，后端会脱敏 Token 和敏感环境变量" icon={ScrollText}>
      <div className="log-controls"><label>组件<select aria-label="日志组件" className="form-select" disabled={busy} value={component} onChange={(e) => { window.location.hash = `#/system?component=${encodeURIComponent(e.target.value)}`; }}>{COMPONENTS.map((name) => <option key={name} value={name}>{componentLabel(name)}</option>)}</select></label>
        <label>日志级别<select className="form-select" value={warningsOnly ? 'warning' : 'all'}
          onChange={event => setWarningsOnly(event.target.value === 'warning')}>
          <option value="all">全部</option><option value="warning">仅告警与错误</option>
        </select></label>
        <label>筛选日志<input type="search" className="form-input" value={keyword} placeholder="输入关键词" onChange={event => setKeyword(event.target.value)} /></label>
        {keyword && <button className="btn btn-ghost" onClick={() => setKeyword('')}>清除</button>}
        <button className="btn btn-secondary" disabled={!matches?.length} onClick={async () => { const ok = await copyTextFromPage((matches ?? []).join('\n')); showToast(ok ? '已复制当前显示的日志' : '请选中日志后手动复制', ok ? 'success' : 'warn'); }}>复制日志</button>
        <button className="btn btn-secondary" disabled={!matches?.length} onClick={() => { downloadText((matches ?? []).join('\n') + '\n', `lovestdns-${component}-${new Date().toISOString().replace(/[:]/g, '-').slice(0, 19)}.txt`); showToast('日志文件已导出', 'success'); }}><Download size={15} />导出日志</button>
        <button className="btn btn-secondary" disabled={busy} onClick={() => void loadLogs()}><ScrollText size={16} />{busy ? '读取中…' : '读取日志'}</button></div>
      {error && <Notice tone="error">{error}</Notice>}{matches && <><p className="suite-note" role="status">{keyword || warningsOnly ? `命中 ${matches.length} / ${logs?.length} 行` : `${matches.length} 行日志`}</p>
        {matches.length ? <div className="suite-log-wrap">
          <div ref={logRef} className="suite-log" tabIndex={0} role="log" aria-label="组件日志"
            onScroll={event => {
              const el = event.currentTarget;
              const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 30;
              followRef.current = nearBottom;
              setAtBottom(nearBottom);
            }}>
            {matches.map((line, idx) => <div key={idx} className="suite-log-line" data-level={classifyLogLevel(line)}>{line || ' '}</div>)}
          </div>
          {!atBottom && <button type="button" className="suite-log-latest" onClick={scrollToBottom}><ArrowDown size={14} />回到底部</button>}
        </div>
          : <Empty icon={ScrollText} title={needle || warningsOnly ? '没有匹配行' : '暂无日志'}>{needle || warningsOnly ? '调整级别或关键词后重试。' : '稍后重新读取，或切换组件。'}</Empty>}</>}{ToastComponent}
    </Section></div>}
  </>}<div className="suite-local-links suite-maintenance-links"><a href="#/deploy">服务信息与主机命令</a><a href="#/config?tab=changes">查看配置差异</a></div></div>;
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
