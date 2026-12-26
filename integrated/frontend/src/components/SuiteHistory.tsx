import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { Download, History, RotateCcw } from 'lucide-react';
import { suiteFetch, errorText, when, bytes, ApiError } from '../suiteApi';
import type { Revision } from '../suiteApi';
import type { FileContent, SaveResult } from '../api';
import { configDiff } from '../configDiff';
import { Empty, Notice, Section } from './SuiteUI';
import { ConfirmDialog } from './ui/Dialog';
import { showToast } from '../feedback';
import { configFileLink } from '../configFiles';
import { invalidateCleanDraft } from '../fileDrafts';

const REASONS: Record<string, string> = { saved: '保存版本', before_save: '保存前版本', unconfirmed_candidate: '待核对的保存候选', recovered_external: '恢复核对时的磁盘版本' };

const FILES = ['custom_env.ini', 'custom_mod.yaml', 'unbound_custom.conf', 'force_forward_list.txt',
  'force_dnscrypt_list.txt', 'force_recurse_list.txt', 'force_ttl_rules.txt', 'custom_cn_mark.txt', 'trackerslist.txt'];

function subscribeHistoryFile(listener: () => void) {
  window.addEventListener('hashchange', listener);
  return () => window.removeEventListener('hashchange', listener);
}

function historyFile() {
  const file = new URLSearchParams(location.hash.split('?')[1]).get('file');
  return file && FILES.includes(file) ? file : FILES[0];
}

export default function SuiteHistory() {
  const file = useSyncExternalStore(subscribeHistoryFile, historyFile);
  return <Section title="配置历史与恢复" subtitle="每个文件保留最多 20 个版本。恢复后仍需根据生效条件应用和验证。" icon={History}>

    <FileHistory key={file} file={file} />
  </Section>;
}

function FileHistory({ file }: { file: string }) {
  const [revisions, setRevisions] = useState<Revision[]>([]);
  const [current, setCurrent] = useState('');
  const [currentRevision, setCurrentRevision] = useState<string | undefined>();
  const [preview, setPreview] = useState<{ revision: number; content: string } | null>(null);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [confirm, setConfirm] = useState(false);
  const controller = useRef<AbortController | null>(null);

  const load = useCallback(async (signal: AbortSignal) => {
    const [history, actual] = await Promise.all([
      suiteFetch<{ revisions: Revision[] }>(`/api/v1/history/${file}`, { signal }),
      suiteFetch<FileContent>(`/api/v1/file/${file}`, { signal }).catch((e) => { if (e instanceof ApiError && e.status === 404) return { content: '', revision: 'missing' }; throw e; }),
    ]);
    if (!signal.aborted) { setRevisions(history.revisions); setCurrent(actual.content); setCurrentRevision(actual.revision); }
  }, [file]);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const abort = new AbortController(); controller.current = abort;
    const timer = setTimeout(() => { void load(abort.signal)
      .catch((e) => { if (!abort.signal.aborted) setError(errorText(e)); })
      .finally(() => { if (!abort.signal.aborted) setBusy(false); }); }, 0);
    return () => { clearTimeout(timer); abort.abort(); };
  }, [load, attempt]);

  const read = async (revision: number) => {
    const signal = controller.current!.signal;
    setBusy(true); setError(''); setNotice(''); setPreview(null); setConfirm(false);
    try { const value = await suiteFetch<{ revision: number; content: string }>(`/api/v1/history/${file}/${revision}`, { signal }); if (!signal.aborted) setPreview(value); }
    catch (e) { if (!signal.aborted) setError(errorText(e)); }
    finally { if (!signal.aborted) setBusy(false); }
  };
  const restore = async () => {
    if (!preview || !confirm) return;
    const signal = controller.current!.signal;
    setBusy(true); setError(''); setConfirm(false);
    try {
      const result = await suiteFetch<SaveResult>(`/api/v1/history/${file}/${preview.revision}/restore`, { method: 'POST', signal, body: JSON.stringify({ expected_revision: currentRevision }) });
      if (signal.aborted) return;
      invalidateCleanDraft(file);
      window.dispatchEvent(new Event('lovestdns-config-changed'));
      setNotice(`${result.message}。${result.condition}。尚未验证每条规则已生效。`);
      showToast(`已恢复 ${file} 至版本 #${preview.revision}`, { tone: 'success' });
      setPreview(null); await load(signal);
    } catch (e) { if (!signal.aborted) setError(errorText(e)); }
    finally { if (!signal.aborted) setBusy(false); }
  };
  const diff = preview ? configDiff(current, preview.content) : null;
  return <div className="suite-history">
    {error && <Notice tone="error">{error} <button disabled={busy} onClick={() => {
      setBusy(true); setError(''); setPreview(null); setConfirm(false); setAttempt(value => value + 1);
    }}>重新读取</button></Notice>}{notice && <Notice>{notice} <a href={configFileLink(file)}>返回文件编辑与应用</a></Notice>}
    <aside className="history-timeline">
    <label className="suite-field">配置文件<select aria-label="历史配置文件" className="form-select" value={file} onChange={(e) => { location.hash = `#/system?tab=history&file=${encodeURIComponent(e.target.value)}`; }}>{FILES.map((name) => <option key={name}>{name}</option>)}</select></label>
    {revisions.length > 0 && <div className="suite-revision-list">{revisions.map((item) => <button aria-pressed={preview?.revision === item.id} className={preview?.revision === item.id ? 'is-selected' : ''} key={item.id} disabled={busy} onClick={() => void read(item.id)}><span><strong>{when(item.created_at)}</strong><small>{REASONS[item.reason] ?? '历史版本'} · {bytes(item.bytes)}</small></span><code>#{item.id} · {item.sha256.slice(0, 10)}</code></button>)}</div>}</aside>
    {!busy && !error && revisions.length === 0 && <Empty title="暂无配置历史">首次保存配置后，将在此展示版本差异与恢复选项。</Empty>}
    {!preview && revisions.length > 0 && <p className="history-placeholder">选择一个历史版本，比较与当前磁盘文件的差异。</p>}
    {preview && <div className="suite-history-preview"><div className="suite-toolbar"><strong>版本 #{preview.revision} → {file}</strong><button className="btn btn-secondary btn-sm" onClick={() => { const url = URL.createObjectURL(new Blob([preview.content], { type: 'text/plain;charset=utf-8' })); const link = document.createElement('a'); link.href = url; link.download = `${file}.revision-${preview.revision}`; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000); }}><Download size={14} />下载此版本</button></div>
      <p className="suite-muted">下方比较当前磁盘文件与将要恢复的版本：红色行会移除，绿色行会恢复。</p>
      {diff ? <pre className="suite-diff">{diff.map((line, i) => <span className={`is-${line.kind}`} key={i}>{line.kind === 'add' ? '+' : line.kind === 'remove' ? '−' : ' '} {line.text || ' '}{'\n'}</span>)}</pre>
        : <Notice tone="warning">文件较大，省略逐行差异。请下载历史版本，并在展开原文后核对。</Notice>}
      <details><summary>查看此历史版本原文</summary><pre className="suite-log">{preview.content}</pre></details>
      <button className="btn btn-secondary" disabled={busy} onClick={() => setConfirm(true)}><RotateCcw size={14} />恢复此版本</button>
      <ConfirmDialog open={confirm} title={`恢复版本 #${preview.revision}`}
        description={<p>将覆盖磁盘上的 <strong>{file}</strong>，当前内容会记录到历史。文件监听可能触发加载，恢复后仍需检查应用状态和目标域名。</p>}
        confirmLabel={`确认恢复版本 #${preview.revision}`} busy={busy}
        onConfirm={() => void restore()} onCancel={() => setConfirm(false)} />
    </div>}
  </div>;
}
