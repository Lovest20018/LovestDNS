import { parseListContent, serializeListContent } from '../domainEditor';
import type { DomainEntry } from '../domainEditor';
import EditorToolbar from '../components/EditorToolbar';
import { useSuiteConfig } from '../suiteContext';
import { useUnsavedChanges } from '../unsaved';
import { draftEpoch } from '../fileDrafts';
import { useFileEditor } from '../useFileEditor';
import { useEffect, useMemo, useState, useSyncExternalStore } from 'react';
import { DOMAIN_LISTS, domainListForFile, domainListLabel } from '../domainLists';
import type { DomainList } from '../domainLists';
import { Plus, X, FileText, Download, Copy, ArrowUp, ArrowDown } from 'lucide-react';
import { useToast } from '../useToast';
import { copyTextFromPage } from '../copyText';
import { downloadText } from '../downloadText';
import { LIST_PAGE_SIZE, pageWindow } from '../pagination';
import ListPagination from '../components/ListPagination';
import './legacy-editors.css';

const PREFIXES = ['domain', 'full', 'regexp', 'keyword'];

const createDomainEntry = (): DomainEntry => ({
  id: -1,
  prefix: 'domain',
  value: '',
  comment: false,
});

const createCommentEntry = (): DomainEntry => ({
  id: -1,
  prefix: '__comment__',
  value: '# ',
  comment: true,
});

function subscribeRoute(listener: () => void) {
  window.addEventListener('hashchange', listener);
  return () => window.removeEventListener('hashchange', listener);
}
const DEFAULT_LIST = domainListForFile('force_dnscrypt_list.txt')!;
const listPreferences = new Map<string, 'visual' | 'text'>();
let preferenceScope = '';
let lastList = DEFAULT_LIST;

const listHash = () => location.hash;

export default function DomainListPage() {
  const { caps } = useSuiteConfig();
  const scope = `${draftEpoch()}:${caps?.instance_id}:${caps?.access_role}`;
  const hash = useSyncExternalStore(subscribeRoute, listHash);
  const [path, query] = hash.split('?');
  const explicitList = path === '#/lists' ? domainListForFile(new URLSearchParams(query).get('file')) : undefined;
  const activeList = explicitList ?? (scope === preferenceScope ? lastList : DEFAULT_LIST);
  useEffect(() => {
    if (path !== '#/lists' || location.hash !== hash) return;
    if (scope !== preferenceScope) {
      listPreferences.clear();
      preferenceScope = scope;
    }
    lastList = activeList;
    if (!explicitList) {
      const params = new URLSearchParams(query);
      params.set('file', activeList.filename);
      history.replaceState(history.state, '', `#/lists?${params}`);
      window.dispatchEvent(new HashChangeEvent('hashchange'));
    }
  }, [activeList, explicitList, hash, path, query, scope]);
  return <DomainFileEditor key={activeList.key} activeList={activeList} scope={scope} />;
}

function DomainFileEditor({ activeList, scope }: { activeList: DomainList; scope: string }) {
  const { showToast, ToastComponent } = useToast();
  const activeTab = activeList.key;
  const [page, setPage] = useState(1);
  const [editMode, setEditMode] = useState<'visual' | 'text'>(() => scope === preferenceScope ? listPreferences.get(activeTab) ?? 'text' : 'text');
  const editor = useFileEditor(activeList.filename, activeList.defaultContent);
  const { content: rawContent, setContent: setRawContent, busy: saving, result: saveResult } = editor;
  const loading = !editor.loaded && !editor.error;
  const loadFailed = !editor.loaded || !!editor.error;
  const loadFile = () => editor.load(true);
  const isTrackerList = activeTab === 'trackerslist';
  const { entries, ruleCount, commentCount, disabledRuleCount } = useMemo(() => {
    const entries = editMode === 'visual' && !isTrackerList ? parseListContent(rawContent) : [];
    let ruleCount = 0, disabledRuleCount = 0;
    for (const entry of entries) {
      if (entry.prefix === '__comment__') continue;
      ruleCount++;
      if (entry.comment) disabledRuleCount++;
    }
    return { entries, ruleCount, commentCount: entries.length - ruleCount, disabledRuleCount };
  }, [editMode, isTrackerList, rawContent]);
  const pagination = pageWindow(entries.length, page);
  if (page !== pagination.page) setPage(pagination.page);
  const showEntry = (index: number) => setPage(Math.floor(index / LIST_PAGE_SIZE) + 1);
  const setEntries = (update: DomainEntry[] | ((old: DomainEntry[]) => DomainEntry[])) => setRawContent(serializeListContent(typeof update === 'function' ? update(entries) : update));
  const getCurrentContent = () => rawContent;
  const hasUnsavedChanges = editor.dirty;
  useUnsavedChanges(hasUnsavedChanges);
  const switchEditMode = (mode: 'visual' | 'text') => { if (!isTrackerList || mode === 'text') { listPreferences.set(activeTab, mode); setEditMode(mode); } };

  const updateEntry = (id: number, field: keyof DomainEntry, val: string | boolean) => {
    setEntries((prev) => prev.map((e) => (e.id === id ? { ...e, [field]: val } : e)));
  };

  const addEntry = () => {
    showEntry(entries.length);
    setEntries((prev) => [
      ...prev,
      createDomainEntry(),
    ]);
  };

  const addCommentEntry = () => {
    showEntry(entries.length);
    setEntries((prev) => [
      ...prev,
      createCommentEntry(),
    ]);
  };

  const insertEntryAfter = (id: number, entry: DomainEntry) => {
    const index = entries.findIndex(e => e.id === id);
    if (index < 0) return;
    const next = [...entries];
    next.splice(index + 1, 0, entry);
    setEntries(next);
    showEntry(index + 1);
  };

  const insertDomainAfter = (id: number) => {
    insertEntryAfter(id, createDomainEntry());
  };

  const insertCommentAfter = (id: number) => {
    insertEntryAfter(id, createCommentEntry());
  };

  const removeEntry = (id: number) => {
    setEntries((prev) => prev.filter((e) => e.id !== id));
  };

  const moveEntry = (id: number, direction: -1 | 1) => {
    const index = entries.findIndex(e => e.id === id);
    const nextIndex = index + direction;
    if (index < 0 || nextIndex < 0 || nextIndex >= entries.length) return;
    const next = [...entries];
    [next[index], next[nextIndex]] = [next[nextIndex], next[index]];
    setEntries(next);
    showEntry(nextIndex);
  };

  const handleCopy = async () => {
    const content = getCurrentContent();
    const copied = await copyTextFromPage(content);
    showToast(copied ? '已复制到剪贴板' : '浏览器无法自动复制，请在文本编辑中选择内容手动复制，或下载文件。');
  };

  const handleDownload = () => downloadText(getCurrentContent(), activeList.filename);

  return (
    <div>
      <fieldset className="suite-editor-fieldset" disabled={saving} aria-busy={saving}>

      <div className="page-header">
        <h2>域名列表管理</h2>
        <p>管理域名分流列表文件。保存后按当前运行参数判断监听条件，再使用查询测试验证。</p>
      </div>

      <div className="tab-bar suite-file-tabs suite-list-tabs">
        {DOMAIN_LISTS.map((list) => (
          <button
            type="button"
            key={list.key}
            aria-pressed={activeTab === list.key}
            className={`tab-item ${activeTab === list.key ? 'active' : ''}`}
            onClick={() => { window.location.hash = `/lists?file=${encodeURIComponent(list.filename)}`; }}
          >
            {domainListLabel(list)}
          </button>
        ))}
      </div>

      <div className="suite-local-links">
        <a href="#/settings?tab=runtime&group=cn_routing">分流模式与上游</a>
        {activeTab === 'force_forward_list' && <a href="#/settings?tab=runtime&group=custom_forward">自定义转发</a>}
        {isTrackerList && <a href="#/settings?tab=runtime&group=cn_routing&setting=CN_TRACKER">Tracker 运行开关</a>}
        <a href="#/ttl">编辑 TTL 规则</a>
      </div>
      <EditorToolbar file={activeList.filename} dirty={hasUnsavedChanges} busy={saving} loaded={editor.loaded} readError={editor.error} message={saveResult?.msg} failed={saveResult?.success === false} result={saveResult?.result} change={saveResult?.change} onSave={() => void editor.save()} />
      {editor.error && <p className="suite-editor-result is-error" role="alert">{editor.error}</p>}

      <div className="card">
        <div className="card-title">{activeList.title}</div>
        <div className="card-desc">{activeList.description}</div>

        <div className="tab-bar" style={{ marginBottom: 16 }}>
          <button type="button" className={`tab-item ${editMode === 'text' ? 'active' : ''}`} aria-pressed={editMode === 'text'} onClick={() => switchEditMode('text')}>文本编辑</button>
          <button
            type="button"
            aria-pressed={editMode === 'visual'}
            className={`tab-item ${editMode === 'visual' ? 'active' : ''}`}
            onClick={() => switchEditMode('visual')}
            disabled={!editor.loaded || isTrackerList}
            title={isTrackerList ? 'Tracker URL 列表仅支持文本编辑' : undefined}
          >
            可视化编辑
          </button>
        </div>

        {isTrackerList && (
          <div className="card-desc" style={{ marginBottom: 16, color: 'var(--accent-amber)' }}>
            trackerslist.txt 每行是 Tracker URL，不是 domain/full/regexp 规则。此文件已禁用可视化编辑，避免保存时误加 domain: 前缀。
          </div>
        )}

        {loading ? (
          <div style={{ padding: 24, textAlign: 'center', color: 'var(--text-muted)' }}>加载中...</div>
        ) : editor.loaded && editMode === 'visual' && !isTrackerList ? (
          <>
            <div className="domain-editor-toolbar">
              <div className="stack-actions">
                <span className="summary-chip">总行 {entries.length}</span>
                <span className="summary-chip">规则 {ruleCount}</span>
                <span className="summary-chip">注释 {commentCount}</span>
                <span className="summary-chip">已禁用 {disabledRuleCount}</span>
              </div>
              <div className="form-hint">每行右侧的“域名 / 注释”会插入到当前行下面；底部按钮用于追加到末尾。</div>
            </div>
            <div className="domain-list-editor">
              {entries.slice(pagination.start, pagination.end).map((entry, row) => {
                const index = pagination.start + row;
                return (
                <div className={`domain-entry ${entry.prefix === '__comment__' ? 'is-comment' : ''}`} key={entry.id}>
                  <span className="domain-entry-index">{index + 1}</span>
                  <span className={`domain-entry-type ${entry.prefix === '__comment__' ? 'comment' : entry.comment ? 'disabled' : 'rule'}`}>
                    {entry.prefix === '__comment__' ? '注释' : entry.comment ? '禁用' : '规则'}
                  </span>
                  {entry.prefix === '__comment__' ? (
                    <input className="form-input" type="text" aria-label={`第 ${index + 1} 行注释`} value={entry.value} placeholder="# 注释说明" onChange={(e) => updateEntry(entry.id, 'value', e.target.value)} style={{ flex: 1 }} />
                  ) : (
                    <>
                      <select className="form-select domain-prefix-select" aria-label={`第 ${index + 1} 行匹配类型`} value={entry.prefix} onChange={(e) => updateEntry(entry.id, 'prefix', e.target.value)}>
                        {PREFIXES.map((p) => (<option key={p} value={p}>{p}:</option>))}
                      </select>
                      <input className="form-input" type="text" aria-label={`第 ${index + 1} 行域名规则`} value={entry.value} placeholder="example.com" onChange={(e) => updateEntry(entry.id, 'value', e.target.value)} />
                      <label style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 12, color: 'var(--text-muted)', whiteSpace: 'nowrap', cursor: 'pointer' }}>
                        <input type="checkbox" checked={entry.comment} onChange={(e) => updateEntry(entry.id, 'comment', e.target.checked)} />注释
                      </label>
                    </>
                  )}
                  <div className="domain-row-actions">
                    {!entry.comment && ['domain', 'full'].includes(entry.prefix) && /^[a-zA-Z0-9][a-zA-Z0-9.-]*$/.test(entry.value.trim()) && <a className="btn btn-secondary btn-sm" href={`#/diagnostics?domain=${encodeURIComponent(entry.value.trim())}`} title="查询当前实例；未保存规则需先保存并按提示应用">查询</a>}
                    <button type="button" className="btn btn-secondary btn-sm" onClick={() => moveEntry(entry.id, -1)} disabled={index === 0} title="上移此行" aria-label={`上移第 ${index + 1} 行`}><ArrowUp size={14} /></button>
                    <button type="button" className="btn btn-secondary btn-sm" onClick={() => moveEntry(entry.id, 1)} disabled={index === entries.length - 1} title="下移此行" aria-label={`下移第 ${index + 1} 行`}><ArrowDown size={14} /></button>
                    <button type="button" className="btn btn-secondary btn-sm" onClick={() => insertDomainAfter(entry.id)} title="在此行后插入域名"><Plus size={14} /> 域名</button>
                    <button type="button" className="btn btn-secondary btn-sm" onClick={() => insertCommentAfter(entry.id)} title="在此行后插入注释"><Plus size={14} /> 注释</button>
                    <button type="button" className="domain-remove-btn" onClick={() => removeEntry(entry.id)} title="删除此行" aria-label={`删除第 ${index + 1} 行`}><X size={16} /></button>
                  </div>
                </div>
                );
              })}
            </div>
            <ListPagination window={pagination} onPage={setPage} label="域名列表分页" />
            <div className="inline-actions">
              <button type="button" className="btn btn-secondary btn-sm" onClick={addEntry}><Plus size={14} /> 添加域名</button>
              <button type="button" className="btn btn-secondary btn-sm" onClick={addCommentEntry}><Plus size={14} /> 添加注释</button>
            </div>
          </>
        ) : (
          <textarea disabled={!editor.loaded} aria-label={activeList.filename + " 文件内容"} className="textarea-code" value={rawContent} onChange={(e) => setRawContent(e.target.value)} rows={15} />
        )}

        <div className="suite-editor-actions" style={{ marginTop: 16, borderTop: '1px solid var(--border-color)', paddingTop: 16, display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
          <button type="button" disabled={!editor.loaded} className="btn btn-secondary btn-sm" onClick={handleCopy}><Copy size={14} /> 复制</button>
          <button type="button" disabled={!editor.loaded} className="btn btn-secondary btn-sm" onClick={handleDownload}><Download size={14} /> 下载</button>
        </div>
      </div>

      <div className="card">
        <div className="card-title">域名匹配语法</div>
        <table className="info-table domain-syntax">
          <thead><tr><th>前缀</th><th>说明</th><th>示例</th></tr></thead>
          <tbody>
            <tr><td><code style={{ color: 'var(--accent-cyan)' }}>domain:</code></td><td>匹配域名及子域名</td><td>domain:03k.org</td></tr>
            <tr><td><code style={{ color: 'var(--accent-cyan)' }}>full:</code></td><td>精确匹配，优先级最高</td><td>full:03k.org</td></tr>
            <tr><td><code style={{ color: 'var(--accent-cyan)' }}>regexp:</code></td><td>Go 标准正则</td><td>regexp:.+\.03k\.org$</td></tr>
            <tr><td><code style={{ color: 'var(--accent-cyan)' }}>keyword:</code></td><td>关键字匹配</td><td>keyword:03k.org</td></tr>
          </tbody>
        </table>
      </div>

      <details className="card suite-editor-help"><summary><FileText size={16} /> 匹配优先级说明</summary>
        <div className="priority-flow">
          <span className="priority-item" style={{ background: 'rgba(139,92,246,0.15)', color: '#8b5cf6' }}>custom_mod (top)</span>
          <span className="priority-arrow">&gt;</span>
          <span className="priority-item" style={{ background: 'rgba(59,130,246,0.15)', color: '#3b82f6' }}>force_forward_list</span>
          <span className="priority-arrow">&gt;</span>
          <span className="priority-item" style={{ background: 'rgba(16,185,129,0.15)', color: '#10b981' }}>force_dnscrypt_list</span>
          <span className="priority-arrow">&gt;</span>
          <span className="priority-item" style={{ background: 'rgba(245,158,11,0.15)', color: '#f59e0b' }}>force_recurse_list</span>
          <span className="priority-arrow">&gt;</span>
          <span className="priority-item" style={{ background: 'rgba(6,182,212,0.15)', color: '#06b6d4' }}>force_ttl_rules</span>
          <span className="priority-arrow">&gt;</span>
          <span className="priority-item" style={{ background: 'rgba(139,92,246,0.15)', color: '#8b5cf6' }}>custom_mod (list)</span>
          <span className="priority-arrow">&gt;</span>
          <span className="priority-item" style={{ background: 'rgba(107,114,128,0.15)', color: '#6b7280' }}>自动分流</span>
        </div>
      </details>

      {loadFailed && !loading && <p role="alert">配置尚未成功读取，保存已停用。<button type="button" className="btn btn-secondary btn-sm" onClick={() => void loadFile()}>重新读取</button></p>}
      {ToastComponent}
      </fieldset>
    </div>
  );
}
