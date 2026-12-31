import { useEffect, useMemo, useState } from 'react';
import { Settings2 } from 'lucide-react';
import { useFileEditor } from '../useFileEditor';
import { ENV_VARS, GROUP_LABELS } from '../types';
import { useSuiteConfig } from '../suiteContext';
import { errorText } from '../suiteApi';
import { envOverrides, editOverride } from '../envEditor';
import { useUnsavedChanges } from '../unsaved';
import { Switch, Badge } from '../components/ui';
import EditorToolbar from '../components/EditorToolbar';
import { Notice, Section } from '../components/SuiteUI';
import './SuitePage.css';

function showSetting(target: HTMLElement, behavior: ScrollBehavior = 'auto') {
  const group = target.closest<HTMLElement>('.suite-settings-group');
  const toolbar = target.closest('.suite-page')?.querySelector('.suite-file-toolbar');
  const margin = Number.parseFloat(getComputedStyle(group ?? target).scrollMarginTop) || 0;
  const offset = margin + (toolbar?.getBoundingClientRect().height ?? 0);
  (target.matches(':disabled') ? group : target)?.focus({ preventScroll: true });
  window.scrollBy({ top: (target.closest('.suite-setting') ?? target).getBoundingClientRect().top - offset - 8, behavior });
}

export default function EnvConfigPage() {
  const { caps, runningEnv, statusError } = useSuiteConfig();
  const running = runningEnv ?? {};
  const [search, setSearch] = useState('');
  useEffect(() => {
    const sync = () => {
      const params = new URLSearchParams(location.hash.split('?')[1]);
      const requestedGroup = params.get('group');
      const group = requestedGroup === 'forward' ? 'custom_forward' : requestedGroup;
      if (!group || !(group in GROUP_LABELS)) return;
      setSearch('');
      const setting = params.get('setting');
      requestAnimationFrame(() => {
        const target = (setting ? document.getElementById(`setting-${setting}`) : null) ?? document.getElementById(`settings-${group}`);
        if (target) showSetting(target);
      });
    };
    sync();
    window.addEventListener('hashchange', sync);
    return () => window.removeEventListener('hashchange', sync);
  }, []);
  const editor = useFileEditor('custom_env.ini');
  const { content, setContent: editContent, loaded, busy, dirty } = editor;
  const saved = editor.baseline ?? '';
  const [error, setError] = useState('');
  const setContent = (value: string) => { setError(''); editContent(value); };
  const load = () => editor.load(true);
  useUnsavedChanges(dirty);
  const values = useMemo(() => envOverrides(content), [content]);
  const savedValues = useMemo(() => envOverrides(saved), [saved]);
  const variables = ENV_VARS.filter((v) => !['DNSPORT', 'HTTP_FILE', 'USE_HOSTS'].includes(v.key));
  const save = async () => {
    setError('');
    try {
      for (const v of variables) {
        if (!Object.hasOwn(values, v.key)) continue;
        const value = values[v.key];
        if (!value) throw new Error(`${v.label}不能为空；如需使用启动设置，请关闭“覆盖”。`);
        if (v.type === 'number' && (!/^\d+$/.test(value) || Number(value) < (v.min ?? 0) || Number(value) > (v.max ?? Number.MAX_SAFE_INTEGER))) throw new Error(`${v.label}超出有效范围。`);
        if (v.key === 'RAW_STALE_MAX_AGE' && Number(value) !== 0 && Number(value) < 60) throw new Error(`${v.label}仅支持 0（不限制）或 60–604800 秒。`);
      }
      await editor.save();
    } catch (e) { setError(errorText(e)); }
  };
  return <div className="suite-page env-workspace">

    {caps?.features.dns_filter && (values.CNAUTO ?? running.CNAUTO) === 'no'
      && <Notice tone="warning">纯递归模式生效后会停用 DNS 过滤。订阅与规则可在恢复 MosDNS 分流时继续使用。</Notice>}
    <EditorToolbar file="custom_env.ini" dirty={dirty} busy={busy} loaded={loaded} readError={editor.error}
      message={error || editor.result?.msg} failed={!!error || editor.result?.success === false}
      result={editor.result?.result} change={editor.result?.change} onSave={() => void save()} onReload={() => void load()} />
    {editor.error && <Notice tone="error">{editor.error}</Notice>}
    <div className="suite-settings-find"><label htmlFor="settings-search">查找设置<input id="settings-search" className="form-input" type="search" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="搜索名称、变量或说明" /></label>{search && <button className="btn btn-secondary btn-sm" onClick={() => setSearch('')}>清除搜索</button>}<nav aria-label="设置分组">{Object.entries(GROUP_LABELS).map(([group, info]) => <a key={group} href={`#settings-${group}`} onClick={(e) => { e.preventDefault(); setSearch(''); setTimeout(() => {
      const target = document.getElementById(`settings-${group}`);
      if (target) showSetting(target, 'smooth');
    }, 0); }}>{info.label}</a>)}</nav><p className="suite-note">关闭覆盖后使用服务启动设置。<a href="#/advanced?file=custom_env.ini">编辑源文件</a></p></div>
    {statusError && <Notice tone="warning">运行值读取失败，当前不展示旧值：{statusError}</Notice>}
    {!variables.some((v) => `${v.label} ${v.key} ${v.description}`.toLowerCase().includes(search.trim().toLowerCase())) && <Notice>没有匹配设置。<button className="btn btn-secondary btn-sm" onClick={() => setSearch('')}>显示全部设置</button></Notice>}
    {Object.entries(GROUP_LABELS).filter(([group]) => variables.some((v) => v.group === group && `${v.label} ${v.key} ${v.description}`.toLowerCase().includes(search.trim().toLowerCase()))).map(([group, info]) => <div id={`settings-${group}`} tabIndex={-1} key={group} className="suite-settings-group"><Section title={info.label} icon={Settings2}>
      <div className="suite-settings-grid">{variables.filter((v) => v.group === group && `${v.label} ${v.key} ${v.description}`.toLowerCase().includes(search.trim().toLowerCase())).map((v) => {
        const enabled = Object.hasOwn(values, v.key);
        const runtime = running[v.key];
        const runtimeLabel = v.options?.find(option => option.value === runtime)?.label;
        const itemDirty = enabled !== Object.hasOwn(savedValues, v.key) || values[v.key] !== savedValues[v.key];
        const value = values[v.key] ?? runtime ?? v.defaultValue;
        const cnOnly = v.requiresCNAUTO && (values.CNAUTO ?? running.CNAUTO) !== 'yes';
        const description = v.key === 'UPDATE' ? '按每日、7 天或 30 天间隔检查规则和 IP 地理位置库（GEOIP）更新；关闭后不执行定时更新。'
          : v.key === 'SERVER_IP' ? '向客户端公布的 DNS 服务器地址，并用于 lovest.dns 记录（兼容 paopao.dns）。不会更改主机监听地址。'
          : v.description;
        return <div className={`suite-setting ${cnOnly ? 'is-inactive' : ''}`} data-overridden={enabled} key={v.key}>
          <div className="setting-fields"><div className="setting-heading"><label className="suite-setting-title" htmlFor={`setting-${v.key}`}><strong>{v.label}</strong><code>{v.key}</code></label>
          <Switch label="覆盖" aria-label={`覆盖服务启动设置 · ${v.label}`} checked={enabled} disabled={busy || !loaded} onChange={(e) => { setContent(editOverride(content, v.key, e.target.checked ? value : null)); }} /></div><p>{description}</p>
          {itemDirty ? <Badge tone="warning">未保存</Badge> : enabled && runtime !== undefined && value !== runtime && <Badge tone="info">待应用确认</Badge>}
          {v.type === 'select' ? <select id={`setting-${v.key}`} className="form-select" value={value} disabled={!enabled || busy} onChange={(e) => { setContent(editOverride(content, v.key, e.target.value)); }}>{!v.options?.some((o) => o.value === value) && <option value={value}>{value || '未设置'}</option>}{v.options?.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}</select>
            : <input id={`setting-${v.key}`} className="form-input" type={v.type === 'number' ? 'number' : 'text'} min={v.min} max={v.max} value={value} placeholder={v.placeholder} disabled={!enabled || busy} onChange={(e) => { setContent(editOverride(content, v.key, e.target.value)); }} />}
          </div>
          {(enabled || itemDirty || runtime === undefined || cnOnly) && <small>运行值：{runtimeLabel ? `${runtimeLabel}（${runtime}）` : runtime ?? '未采集'}{itemDirty ? (enabled ? ' · 草稿：覆盖值未保存' : ' · 草稿：改用服务启动设置，未保存') : enabled && runtime !== undefined && value !== runtime ? ' · 已保存目标与运行值不同，待应用确认' : ''}{cnOnly ? ' · 当前目标模式未开启智能分流' : ''}</small>}
        </div>;
      })}</div>
    </Section></div>)}
    <Notice>DNS 监听地址和端口、Web 端口、目录与资源限制由主机服务配置管理。修改这些参数后使用实例控制命令重启服务。 <a href="#/settings?tab=service&section=commands">查看主机命令</a></Notice>
  </div>;
}
