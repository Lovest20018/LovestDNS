import { Badge } from './ui';
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { dirtyFileNames, subscribeFileDraft } from '../fileDrafts';
import { RefreshCw } from 'lucide-react';
import { suiteFetch, errorText } from '../suiteApi';
import { useSuiteConfig } from '../suiteContext';
import { isActiveTask, useMaintenance } from '../maintenanceContext';
import { configFileAction, configFileLabel, configFileLink } from '../configFiles';
import { Empty } from './SuiteUI';

type Row = { filename: string; revision: string; state: 'unknown' | 'recorded' | 'changed'; recorded_at: number | null; action: string | null };
type State = { files: Row[]; scope: string; sampled_at: number; verified: false };
const LABELS = { unknown: '本次启动后暂无应用记录', recorded: '与应用记录一致' };
const subscribeDrafts = (listener: () => void) => subscribeFileDraft('*', listener);

export default function ConfigState({ compact = false }: { compact?: boolean }) {
  const { paused, error: connectionError } = useSuiteConfig();
  const { tasks } = useMaintenance();
  const applying = tasks.some(task => task.action !== 'save_redis_snapshot' && isActiveTask(task));
  const drafts = useSyncExternalStore(subscribeDrafts, dirtyFileNames);
  const [value, setValue] = useState<State | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const inFlight = useRef<AbortController | null>(null);
  const read = useCallback(async () => {
    inFlight.current?.abort();
    const request = new AbortController();
    inFlight.current = request;
    setBusy(true);
    try {
      const data = await suiteFetch<State>('/api/v1/config/state', { signal: request.signal });
      if (!request.signal.aborted) { setValue(data); setError(''); }
    } catch (e) {
      if (!request.signal.aborted) { setValue(null); setError(errorText(e)); }
    } finally {
      if (inFlight.current === request) { inFlight.current = null; setBusy(false); }
    }
  }, []);
  useEffect(() => {
    const timer = window.setTimeout(() => void read(), 0);
    window.addEventListener('lovestdns-config-changed', read);
    return () => {
      window.clearTimeout(timer);
      inFlight.current?.abort();
      inFlight.current = null;
      window.removeEventListener('lovestdns-config-changed', read);
    };
  }, [read]);
  useEffect(() => {
    if (paused) return;
    const timer = window.setInterval(() => { if (!document.hidden && !inFlight.current) void read(); }, 30000);
    return () => window.clearInterval(timer);
  }, [paused, read]);
  const draftNames = new Set(drafts.split(',').filter(Boolean));
  const historical = !!connectionError || paused;
  const rows = (items: Row[]) => items.map((row) => <div className="suite-config-version" key={row.filename}>
    <strong title={row.filename}>{configFileLabel(row.filename)}</strong>
    <div className="suite-config-badges">
      {draftNames.has(row.filename) && <Badge tone="warning">有未保存草稿</Badge>}
      <Badge tone={historical || applying ? 'neutral' : row.state === 'changed' ? 'warning' : row.state === 'recorded' ? 'accent' : 'neutral'}>
        {(historical || applying) && '上次核对 · '}{row.state === 'changed'
          ? ['custom_env.ini', 'unbound_custom.conf', 'custom_mod.yaml'].includes(row.filename) ? '已保存 · 待应用' : '已保存 · 待验证'
          : LABELS[row.state]}
      </Badge>
    </div>
    <small>{row.state === 'changed' ? configFileAction(row.filename) : row.recorded_at ? `上次任务记录 ${new Date(row.recorded_at * 1000).toLocaleString('zh-CN')}` : '可查询目标域名进行验证'} · <a href={configFileLink(row.filename)}>查看配置</a></small>
  </div>);
  if (compact) {
    let label = '读取配置状态…';
    let href = '#/config';
    if (applying) return null;
    if (drafts) label = '查看未保存草稿';
    else if (error) return <p className="suite-note">暂时无法核对配置记录。<button className="btn btn-secondary btn-sm" disabled={busy} onClick={() => void read()}>重新核对</button></p>;
    else if (value && historical) label = '查看上次核对的配置记录';
    else if (value) {
      const changed = value.files.filter((row) => row.state === 'changed').length;
      if (!changed) {
        const unknown = value.files.filter((row) => row.state === 'unknown').length;
        const recorded = value.files.length - unknown;
        const summary = !recorded ? '本次启动后暂无配置应用记录。'
          : unknown ? `${recorded} 项配置与应用记录一致，${unknown} 项暂无本次启动的应用记录。` : '配置与应用记录一致。';
        return <p className="suite-note">{summary} <a href="#/config">查看配置记录</a></p>;
      }
      label = `处理 ${changed} 项已保存修改`;
      href = '#/config?tab=changes';
    }
    return <div className="suite-config-summary"><a className="btn btn-secondary btn-sm" href={href}>{label}</a></div>;
  }
  const needsReview = (row: Row) => row.state === 'changed' || draftNames.has(row.filename);
  const changed = value?.files.filter(needsReview) ?? [];
  const rest = value?.files.filter(row => !needsReview(row)) ?? [];
  return <div className="card suite-config-state" id="config-changes" tabIndex={-1}><div className="card-title">配置版本与应用记录<button className="btn btn-secondary btn-sm" aria-label="刷新配置版本" disabled={busy} onClick={() => void read()}><RefreshCw size={13} />刷新</button></div>
    <p className="suite-note">草稿仅保留在当前浏览器标签页。应用记录来自服务器，版本一致或监听文件自动加载后，仍需查询目标域名核对解析结果。</p>
    {applying && <p role="status">任务完成后自动核对配置记录。</p>}
    {error && !applying && <p role="status">暂时无法核对配置版本。{error}</p>}
    {!value && !error && !applying && <p role="status">读取配置版本…</p>}
    {value && <>{!value.files.length && <Empty title="尚无配置版本记录">可刷新版本，或在配置页核对文件内容。</Empty>}{rows(changed)}{rows(rest.slice(0, 3))}{rest.length > 3 && <details><summary>其他配置（{rest.length - 3}）</summary>{rows(rest.slice(3))}</details>}</>}
  </div>;
}
