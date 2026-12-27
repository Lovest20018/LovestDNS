import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { Download, ExternalLink, RefreshCw, Upload } from 'lucide-react';
import { errorText, softwareUpdate, softwareUpdateUpload } from '../suiteApi';
import type { SoftwareUpdateStatus } from '../suiteApi';
import { dirtyFileDrafts, subscribeFileDraft } from '../fileDrafts';
import { useUpdateNetwork } from '../updateNetworkContext';
import { Notice, Section } from './SuiteUI';
import { ConfirmDialog } from './ui/Dialog';
import { showToast } from '../feedback';

const BUSY = new Set(['queued', 'checking', 'downloading', 'verifying', 'installing']);
const MAX_LOCAL_ARCHIVE = 256 * 1024 * 1024;
const PHASES: Record<string, string> = { queued: '等待执行', checking: '检查更新中', downloading: '下载安装包',
  verifying: '校验安装包', installing: '备份并安装', succeeded: '更新完成', failed: '操作失败' };

function extractSha256(raw: string): string {
  const match = raw.trim().match(/\b([0-9a-fA-F]{64})\b/);
  return match ? match[1].toLowerCase() : raw.trim().toLowerCase();
}

function bytesToBase64(bytes: Uint8Array): string {
  let binary = '';
  for (let i = 0; i < bytes.length; i += 32768) {
    binary += String.fromCharCode(...bytes.subarray(i, i + 32768));
  }
  return btoa(binary);
}

function randomUploadId(): string {
  return [...crypto.getRandomValues(new Uint8Array(16))].map(v => v.toString(16).padStart(2, '0')).join('');
}

export default function SoftwareUpdate({ loadedVersion }: { loadedVersion: string }) {
  const [versionAtMount] = useState(loadedVersion);
  const [status, setStatus] = useState<SoftwareUpdateStatus | null>(null);
  const [error, setError] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [confirmDigest, setConfirmDigest] = useState('');
  const [localFile, setLocalFile] = useState<File | null>(null);
  const [localSha, setLocalSha] = useState('');
  const [localConfirm, setLocalConfirm] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [committing, setCommitting] = useState(false);
  const [uploadProgress, setUploadProgress] = useState('');
  const [localError, setLocalError] = useState('');
  const uploadAbort = useRef<AbortController | null>(null);
  const fileInput = useRef<HTMLInputElement | null>(null);
  const shaInput = useRef<HTMLInputElement | null>(null);
  const epoch = useRef(0);
  const reading = useRef<{ signal?: AbortSignal } | null>(null);
  const pollingActive = useRef(false);
  const unsaved = useSyncExternalStore(useCallback(listener => subscribeFileDraft('*', listener), []), dirtyFileDrafts);
  const { saved: network, dirty: networkDirty, saving: networkSaving } = useUpdateNetwork();
  const networkBlocked = networkDirty || networkSaving;
  const applyBlocked = unsaved || networkBlocked;
  const refresh = useCallback(async (signal?: AbortSignal) => {
    if (reading.current && !reading.current.signal?.aborted) return;
    const read = { signal };
    reading.current = read;
    const requestEpoch = epoch.current;
    try {
      const value = await softwareUpdate(undefined, signal);
      if (!signal?.aborted && requestEpoch === epoch.current) {
        setStatus(value); setError(''); pollingActive.current = BUSY.has(value.phase ?? '');
      }
    } catch (e) { if (!signal?.aborted && requestEpoch === epoch.current) setError(errorText(e)); }
    finally { if (reading.current === read) reading.current = null; }
  }, []);
  const phase = status?.phase ?? 'idle';
  const active = BUSY.has(phase);
  const jobId = status?.job_id;
  useEffect(() => {
    const abort = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      if (!document.hidden) await refresh(abort.signal);
      if (!abort.signal.aborted) timer = setTimeout(poll, document.hidden ? 30000 : pollingActive.current ? 2000 : 20000);
    };
    void poll();
    return () => { abort.abort(); clearTimeout(timer); };
  }, [refresh, jobId, networkSaving]);
  useEffect(() => () => { uploadAbort.current?.abort(); }, []);
  const release = status?.release;
  const available = phase === 'ready' && !!release && status?.release_relation === 'newer';
  const message = phase === 'ready' && release && !status?.release_relation ? '请重新检查更新以核对版本。' : status?.message;
  const confirm = available && release?.archive_sha256 === confirmDigest;
  const normalizedLocalSha = extractSha256(localSha);
  const localValid = !!localFile && localFile.size > 0 && localFile.size <= MAX_LOCAL_ARCHIVE && /^[a-f0-9]{64}$/.test(normalizedLocalSha);
  const submit = async (action: 'check' | 'apply') => {
    if (active || submitting || uploading || networkBlocked || (action === 'apply' && (!available || applyBlocked))) return;
    epoch.current++;
    setSubmitting(true); setError(''); setConfirmDigest('');
    try {
      const value = await softwareUpdate(action === 'check' ? { action } : {
        action, version: release!.version, archive_sha256: release!.archive_sha256,
      });
      setStatus(value); pollingActive.current = BUSY.has(value.phase ?? '');
      showToast(action === 'check' ? '已开始检查最新版本。' : `已提交更新任务（${release!.version}）。`, { tone: 'info' });
    } catch (e) {
      setError(`${errorText(e)}。若响应中断，请先重新读取状态，任务不会因关闭网页而取消。`);
      void refresh();
    } finally { setSubmitting(false); }
  };
  const submitLocal = async () => {
    if (!localFile || !localValid || active || submitting || uploading || unsaved || status?.supported !== true) return;
    setLocalConfirm(false);
    setLocalError('');
    setUploading(true);
    setUploadProgress('正在初始化上传会话…');
    const id = randomUploadId();
    const controller = new AbortController();
    uploadAbort.current = controller;
    let dispatched = false;
    try {
      const begin = await softwareUpdateUpload({ operation: 'begin', id, sha256: normalizedLocalSha, size: localFile.size }, controller.signal);
      const chunkBytes = Number(begin.chunk_bytes) || 512 * 1024;
      let offset = Number(begin.received) || 0;
      while (offset < localFile.size) {
        if (controller.signal.aborted) throw new Error('已取消本地安装包上传');
        const slice = new Uint8Array(await localFile.slice(offset, offset + chunkBytes).arrayBuffer());
        const res = await softwareUpdateUpload({ operation: 'chunk', id, offset, data: bytesToBase64(slice) }, controller.signal);
        const nextOffset = Number(res.received);
        if (!Number.isFinite(nextOffset) || nextOffset <= offset || nextOffset > localFile.size) {
          throw new Error('上传进度异常，请重新选择文件上传');
        }
        offset = nextOffset;
        setUploadProgress(`已上传 ${Math.round((offset / localFile.size) * 100)}%`);
      }
      setUploadProgress('上传完成，正在校验 SHA-256 并提交后台安装…');
      epoch.current++;
      dispatched = true;
      setCommitting(true);
      uploadAbort.current = null;
      const queued = await softwareUpdateUpload({ operation: 'commit', id }, controller.signal) as unknown as SoftwareUpdateStatus;
      setStatus(queued);
      pollingActive.current = BUSY.has(queued.phase ?? 'queued');
      setUploadProgress('');
      setLocalFile(null);
      setLocalSha('');
      if (fileInput.current) fileInput.current.value = '';
      showToast('本地安装包已上传并提交后台更新。', { tone: 'info' });
    } catch (e) {
      if (!dispatched) {
        void softwareUpdateUpload({ operation: 'cancel', id }).catch(() => {});
      }
      setUploadProgress('');
      setLocalError(dispatched ? errorText(e) + "。请先核对后台更新状态。" : controller.signal.aborted ? '已取消上传。' : `${errorText(e)}`);
      void refresh();
    } finally {
      uploadAbort.current = null;
      setUploading(false);
      setCommitting(false);
    }
  };
  return <Section title="版本与更新状态" subtitle="官方 GitHub 发行版 · Linux amd64" icon={Download}
    actions={<button className="btn btn-secondary" disabled={active || submitting || uploading || networkBlocked || status?.supported !== true}
      onClick={() => void submit('check')}><RefreshCw size={14} />{active && status?.action === 'check' ? '正在检查…' : '检查更新'}</button>}>
    {!status && !error && <p className="suite-muted">正在读取更新状态…</p>}
    {status?.supported === false && <Notice tone="info">{status.reason}</Notice>}
    {status?.supported && <>
      <div className="suite-software-versions">
        <div><span>当前版本</span><strong>{status.current_version}</strong></div>
        {release && <div><span>最新发布{release.prerelease ? ' · 预发布版' : ''}</span><strong>{release.version}</strong></div>}
        {network && <div><span>更新通道</span><strong>{network.channel === 'stable' ? '仅正式版' : '包含预览版'}</strong></div>}
      </div>
      <p className="suite-muted">安装前校验官方安装包并备份现有配置与数据。升级时 DNS 和网页会短暂重启，失败时尝试恢复原版本；关闭网页不会中断任务。</p>
      {networkBlocked && <Notice tone="warning">{networkSaving ? '正在保存更新设置并提交检查。' : '更新设置有未保存的修改。请保存或还原后继续。'}</Notice>}
      {(active || message) && <Notice tone={phase === 'failed' ? 'error' : 'info'}>
        {active && <strong>{PHASES[phase]} · </strong>}{message}
        {active && error && <span> 正在等待服务恢复，页面会继续读取结果。</span>}
      </Notice>}
      {status.checked_at && <p className="suite-muted">上次检查：{new Date(status.checked_at * 1000).toLocaleString()}</p>}
      {release && <details className="suite-debug"><summary>查看版本说明</summary><pre className="suite-update-notes">{release.notes || '发行版未提供补充说明。'}</pre>
        <a href={release.url} target="_blank" rel="noreferrer"><ExternalLink size={13} />打开官方发行页</a></details>}
      {available && <div className="suite-update-actions">
        {unsaved && <Notice tone="warning">有未保存的配置草稿，请先保存或还原，再更新软件。</Notice>}
        <button className="btn btn-primary" disabled={submitting || applyBlocked} onClick={() => setConfirmDigest(release!.archive_sha256)}>升级到 {release!.version}</button>
        <ConfirmDialog open={confirm} title="确认软件更新"
          description={<p>确认更新到 <strong>{release!.version}</strong>？{release!.prerelease ? '这是预发布版本。' : ''}升级会短暂重启 DNS 与网页服务。</p>}
          confirmLabel="确认更新并重启" busy={submitting || applyBlocked}
          onConfirm={() => void submit('apply')} onCancel={() => setConfirmDigest('')} />
      </div>}
      {phase === 'succeeded' && status.current_version !== versionAtMount && <button className="btn btn-primary" onClick={() => window.location.reload()}>刷新页面使用新版本</button>}
      <details className="suite-local-update">
        <summary>本地安装包手动更新（离线）</summary>
        <div className="suite-local-update-body">
          <p className="suite-muted">遇到 GitHub 限流或在线同步失败时，可手动下载官方 <code>lovestdns-native-debian-amd64.tar.gz</code> 及对应 <code>.sha256</code> 文件并在此上传升级。安装前会校验外层与包内全部文件摘要并自动备份，失败自动回退。<a href="https://github.com/Lovest20018/LovestDNS/releases" target="_blank" rel="noreferrer"><ExternalLink size={12} /> 官方发布页</a></p>
          {unsaved && <Notice tone="warning">有未保存的配置草稿，请先保存或还原，再上传本地安装包。</Notice>}
          <div className="suite-local-update-grid">
            <label>本地安装包（.tar.gz，最大 256 MiB）
              <input ref={fileInput} type="file" accept=".tar.gz,.tgz,application/gzip" disabled={uploading || active}
                onChange={event => { setLocalFile(event.target.files?.[0] ?? null); setLocalError(''); }} />
            </label>
            <label>官方 SHA-256（64 位十六进制，支持直接粘贴 .sha256 文件内容）
              <div className="suite-local-sha-row">
                <input type="text" autoComplete="off" spellCheck={false} disabled={uploading || active}
                  placeholder="粘贴 64 位 SHA-256 或点击右侧读取 .sha256 文件" value={localSha}
                  onChange={event => { setLocalSha(event.target.value); setLocalError(''); }} />
                <button type="button" className="btn btn-secondary btn-sm" disabled={uploading || active}
                  onClick={() => shaInput.current?.click()}>读取 .sha256</button>
                <input ref={shaInput} hidden type="file" accept=".sha256,.txt,text/plain"
                  onChange={async event => {
                    const picked = event.target.files?.[0];
                    if (picked) { setLocalSha(extractSha256(await picked.text())); setLocalError(''); }
                    event.target.value = '';
                  }} />
              </div>
            </label>
          </div>
          <div className="suite-update-network-actions">
            <button type="button" className="btn btn-primary" disabled={!localValid || uploading || active || submitting || unsaved}
              onClick={() => setLocalConfirm(true)}><Upload size={14} />{uploading ? '正在上传…' : '上传并安装本地包'}</button>
            {uploading && !committing && <button type="button" className="btn btn-secondary" onClick={() => uploadAbort.current?.abort()}>取消上传</button>}
          </div>
          {uploadProgress && <p className="suite-note" role="status">{uploadProgress}</p>}
          {localError && <Notice tone="error">{localError}</Notice>}
          <ConfirmDialog open={localConfirm} title="确认本地安装包更新"
            description={<p>将上传 <strong>{localFile?.name}</strong> 并校验 SHA-256 后备份安装。升级会短暂重启 DNS 与网页服务，若校验或健康检查失败将自动回退原版本。</p>}
            confirmLabel="确认上传并升级" busy={uploading || active}
            onConfirm={() => void submitLocal()} onCancel={() => setLocalConfirm(false)} />
        </div>
      </details>
    </>}
    {error && (!active || !status) && <Notice tone="error">{error}<button className="btn btn-secondary" disabled={submitting} onClick={() => void refresh()}>重新读取状态</button></Notice>}
  </Section>;
}
