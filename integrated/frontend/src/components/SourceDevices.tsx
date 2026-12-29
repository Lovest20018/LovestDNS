import { useEffect, useMemo, useState } from 'react';
import { ChevronDown, Network, Plus, RefreshCw, Search, Settings2 } from 'lucide-react';
import { diagnosticHash, parseDiagnosticRoute } from '../diagnosticRoute';
import { pendingSources, recentMacs, sourceAddressKey, summarizeDevice, useSourceDevices } from '../sourceDevices';
import type { DeviceAction, PendingSources, SourceDevice, SourceMacSettings } from '../sourceDevices';
import { useSourceObservations } from '../useSourceObservations';
import { ObservationInfo, ObservationPanel } from './SourceObservations';
import type { Observation } from '../sourceDevices';
import { ApiError, errorText, when } from '../suiteApi';
import { useSuiteConfig } from '../suiteContext';
import { Empty, Notice, Section } from './SuiteUI';
import { MacEvidenceText, SourceMacLookup, SourceMacSettingsPanel } from './SourceMacControls';
import ListPagination from './ListPagination';
import DeviceImport from './DeviceImport';
import { pageWindow } from '../pagination';
import './SourceDevices.css';

const recordRoute = parseDiagnosticRoute('#/diagnostics?tab=records');
const deviceLabel = (device: SourceDevice) => device.addresses.length
  ? device.name + ' · ' + device.addresses[0] + (device.addresses.length > 1 ? ' 等 ' + device.addresses.length + ' 个地址' : '')
  : device.name + ' · ' + (device.legacy_ip ?? '无绑定地址');

export function SourceAddress({ ip, name }: { ip: string; name?: string }) {
  return <span className="source-address">{name && <span className="source-address-name">{name}
    <span className="source-address-separator" aria-hidden="true"> · </span></span>}<code>{ip}</code></span>;
}

export function SourceDeviceEditor({ address, name = '', onClose, draft: controlledDraft, targetDeviceId, revalidating, onSaved }: {
  address?: string; name?: string; onClose?: () => void; targetDeviceId?: string;
  draft?: { value: string; onChange: (value: string) => void };
  revalidating?: boolean; onSaved?: (ip: string) => void;
}) {
  const { groups, owners, change, loaded } = useSourceDevices();
  const [ip, setIp] = useState(address ?? '');
  const source = sourceAddressKey(address ?? ip);
  const owner = owners[source];
  const [selected, setSelected] = useState('');
  const target = targetDeviceId ?? (selected || (owner ? 'rename' : 'new'));
  const destination = groups.find(device => device.device_id === target);
  const [localDraft, setLocalDraft] = useState(name);
  const draft = controlledDraft?.value ?? localDraft;
  const setDraft = controlledDraft?.onChange ?? setLocalDraft;
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<{ text: string; error: boolean }>();
  const [confirmation, setConfirmation] = useState('');
  const sameName = target === 'new' && draft.trim()
    ? groups.filter(device => device.name.toLowerCase() === draft.trim().toLowerCase()) : [];
  const transfer = owner && (target === 'new' || (destination && destination.device_id !== owner.device_id));
  const fingerprint = JSON.stringify([source, owner?.device_id, target, draft.trim()]);
  const confirmed = confirmation === fingerprint;
  const submit = async (action: DeviceAction) => {
    setBusy(true);
    setFeedback(undefined);
    try {
      await change(action);
      onSaved?.(source);
      if (onClose) onClose();
      else {
        setIp(''); setDraft(''); setSelected(''); setConfirmation('');
        setFeedback({ text: '备注已保存', error: false });
      }
    } catch (error) {
      setConfirmation('');
      setFeedback({ text: errorText(error), error: true });
    } finally { setBusy(false); }
  };
  const needsName = target === 'new' || target === 'rename';
  const actionLabel = transfer ? (confirmed ? '确认转移' : '转移地址')
    : sameName.length ? '仍然新建' : needsName ? '保存备注' : '关联地址';
  return <form className="source-device-editor" onSubmit={event => {
    event.preventDefault();
    if (busy || revalidating || !loaded || !source || (needsName && !draft.trim())) return;
    if (transfer && !confirmed) { setConfirmation(fingerprint); return; }
    const previous = owner?.device_id ?? null;
    if (target === 'rename' && owner) void submit({ action: 'rename', device_id: owner.device_id, name: draft });
    else if (target === 'new') void submit({ action: 'create', ip: source, name: draft, previous_device_id: previous,
      allow_duplicate: sameName.length > 0 });
    else if (destination) void submit({ action: 'bind', ip: source, device_id: destination.device_id, previous_device_id: previous });
  }}>
    {!address && <label>来源 IP<input className="form-input" required maxLength={45} value={ip}
      placeholder="IPv4 或 IPv6" onChange={event => setIp(event.target.value)} /></label>}
    {!targetDeviceId && (groups.length > 0 || owner) && <label>地址归属<select className="form-select" value={target}
      onChange={event => setSelected(event.target.value)}>
      {owner && <option value="rename">编辑 {owner.name}</option>}
      <option value="new">新建设备</option>
      {groups.filter(device => device.device_id !== owner?.device_id).map(device => <option key={device.device_id}
        value={device.device_id}>{deviceLabel(device)}</option>)}
    </select></label>}
    {needsName && <label>备注名称<input className="form-input" required maxLength={64} value={draft}
      onChange={event => setDraft(event.target.value)} /></label>}
    <div className="suite-button-row">
      <button type="submit" className="btn btn-primary btn-sm" disabled={busy || revalidating || !loaded || !source || (needsName && !draft.trim())
        || (target === 'rename' && !owner) || (!needsName && !destination)}>{actionLabel}</button>
      {address && owner && target === 'rename' && <button type="button" className="btn btn-secondary btn-sm" disabled={busy || revalidating}
        onClick={() => void submit({ action: 'unbind', ip: source, device_id: owner.device_id })}>解绑此地址</button>}
      {onClose && <button type="button" className="btn btn-secondary btn-sm" disabled={busy} onClick={onClose}>取消</button>}
    </div>
    {!!sameName.length && <Notice>已有同名设备。{sameName.map(device => <button key={device.device_id}
      type="button" className="btn btn-secondary btn-sm" onClick={() => setSelected(device.device_id)}>关联到 {deviceLabel(device)}</button>)}</Notice>}
    {transfer && confirmed && <Notice tone="warning">将 <code>{source}</code> 从「{owner.name}」转移到「{destination?.name ?? draft.trim()}」？</Notice>}
    {feedback && <Notice tone={feedback.error ? 'error' : undefined}>{feedback.text}</Notice>}
  </form>;
}

type PendingPosition = { page: PendingSources; offset: number };
const pageSize = 25;

function usePendingPage(instance: string, macRevision?: string) {
  const { groups, catalogRevision, loaded, reload } = useSourceDevices();
  const [hours, setHours] = useState(1);
  const [search, setSearch] = useState('');
  const [position, setPosition] = useState<PendingPosition | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [result, setResult] = useState<{ key: string; groups: SourceDevice[]; page?: PendingSources; offset: number; error?: string }>();
  const pinned = position?.page.catalog_revision === catalogRevision ? position : null;
  const offset = pinned?.offset ?? 0;
  const params = new URLSearchParams({ hours: String(hours), limit: String(pageSize) });
  if (search) params.set('search', search);
  if (pinned) {
    params.set('offset', String(offset));
    params.set('end', String(pinned.page.end));
    params.set('snapshot', String(pinned.page.snapshot));
    params.set('catalog_revision', pinned.page.catalog_revision);
  }
  const query = params.toString();
  const key = instance + '@' + query + '@' + refresh + '@' + (macRevision ?? '');
  const current = result?.key === key && result.groups === groups ? result : undefined;
  const page = result?.page;
  const showingCurrent = !!current && !current.error;
  const pageOffset = result?.offset ?? 0;
  useEffect(() => {
    if (!loaded || !instance) return;
    const controller = new AbortController();
    void pendingSources(instance, new URLSearchParams(query), controller.signal).then(data => {
      if (controller.signal.aborted) return;
      setResult({ key, groups, page: data, offset });
      if (data.catalog_revision !== catalogRevision) reload();
    }).catch(error => {
      if (controller.signal.aborted) return;
      setResult(old => ({ key, groups, page: old?.page, offset: old?.offset ?? 0, error: errorText(error) }));
      if (error instanceof ApiError && error.status === 409) reload();
    });
    return () => controller.abort();
  }, [catalogRevision, groups, instance, key, loaded, offset, query, reload]);
  const refreshPage = () => { setPosition(null); setRefresh(value => value + 1); };
  return { hours, setHours, search, setSearch, page, pageOffset, setPosition, refreshPage, showingCurrent,
    error: current?.error, loading: loaded && !current };
}

function PendingList({ state, observations }: {
  state: ReturnType<typeof usePendingPage>; observations: Map<string, Observation>;
}) {
  const { change } = useSourceDevices();
  const { hours, setHours, search, setSearch, page, pageOffset, setPosition, refreshPage, showingCurrent, error, loading } = state;
  const [draft, setDraft] = useState('');
  const [editing, setEditing] = useState('');
  const [binding, setBinding] = useState('');
  const [bindingError, setBindingError] = useState('');
  const firstPage = () => { setEditing(''); setBindingError(''); refreshPage(); };
  const accept = async (ip: string, hint: NonNullable<PendingSources['items'][number]['mac_hint']>) => {
    setBinding(ip); setBindingError('');
    try { await change({ action: 'accept_mac', device_id: hint.device_id, ip, scope: hint.scope, mac: hint.mac }); }
    catch (reason) { setBindingError(errorText(reason)); }
    finally { setBinding(''); }
  };
  const adopt = async (ip: string, name: string) => {
    setBinding(ip); setBindingError('');
    try { await change({ action: 'create', ip, name, allow_duplicate: false, previous_device_id: null }); }
    catch (reason) { setBindingError(errorText(reason)); }
    finally { setBinding(''); }
  };
  return <div className="source-device-section">
    <form className="source-toolbar" onSubmit={event => { event.preventDefault(); setSearch(draft.trim()); firstPage(); }}>
      <label className="source-device-search"><Search size={16} aria-hidden="true" />
        <input type="search" value={draft} maxLength={45} className="form-input" placeholder="搜索来源 IP" aria-label="搜索来源 IP"
          onChange={event => { setDraft(event.target.value); if (!event.target.value && search) { setSearch(''); firstPage(); } }} /></label>
      <select className="form-select" aria-label="统计范围" value={hours} onChange={event => { setHours(Number(event.target.value)); firstPage(); }}>
        <option value={1}>最近 1 小时</option><option value={24}>最近 24 小时</option>
      </select>
      <button type="submit" className="btn btn-secondary">搜索</button>
      <button type="button" className="btn btn-ghost" onClick={firstPage}><RefreshCw size={15} />刷新来源</button>
    </form>
    {error && <Notice tone="error">{error}{page && '。以下为上次结果。'}</Notice>}
    {bindingError && <Notice tone="error">{bindingError}</Notice>}
    {loading && <p role="status">正在读取待备注来源…{page && '以下为上次结果。'}</p>}
    {page && <>
      <p className="suite-note">{page.total.toLocaleString()} 个来源 · {when(page.start)} – {when(page.end)}
        {page.coverage === 'partial' ? ' · 部分覆盖' : page.coverage === 'unknown' ? ' · 覆盖未知' : ' · 覆盖完整'}</p>
      {!page.status.enabled && <Notice>查询记录已关闭。<a href="#/diagnostics?tab=records&manage=1">管理采集</a></Notice>}
      {page.history_changed && <p className="suite-note">该时段的较早记录可能已清理，可以刷新来源重查。</p>}
      {page.items.length ? <ul className="source-device-list source-pending">{page.items.map(item => {
        const observation = observations.get(sourceAddressKey(item.ip));
        const suggested = observation?.name?.split('.')[0];
        return <li key={item.ip}>
          <div className="source-pending-ip"><a href={diagnosticHash({ ...recordRoute, source: item.ip, start: page.start, end: page.end, snapshot: page.snapshot })}>
            <code>{item.ip}</code></a>
            <span className="suite-note">{item.count.toLocaleString()} 次查询 · 最近 {when(item.last_seen)}</span></div>
          <ObservationInfo item={observation} />
          <div className="suite-button-row source-pending-actions">
            <button type="button" className="btn btn-secondary btn-sm" aria-expanded={editing === item.ip} disabled={!showingCurrent || !!binding}
              onClick={() => setEditing(editing === item.ip ? '' : item.ip)}>添加备注</button>
            {suggested && !item.mac_hint && !observation?.changed && !observation?.pending && !observation?.confirmed_name && <button type="button"
              className="btn btn-secondary btn-sm" disabled={!showingCurrent || !!binding}
              onClick={() => void adopt(item.ip, suggested)}>采用「{suggested}」</button>}
          </div>
          {item.mac_hint && <div className="source-mac-hint">
            <span>可能属于「{item.mac_hint.name}」</span>
            <MacEvidenceText value={item.mac_hint} />
            {item.mac_hint.confirmable ? <>
              <span className="suite-note">确认后将此 IP 按手工绑定保存。</span>
              <button type="button" className="btn btn-secondary btn-sm" disabled={!showingCurrent || !!binding}
                onClick={() => { if (item.mac_hint) void accept(item.ip, item.mac_hint); }}>确认关联</button>
            </>
              : <span className="suite-note">等设备再次查询后刷新来源。</span>}
          </div>}
          {editing === item.ip && <SourceDeviceEditor address={item.ip} revalidating={!showingCurrent} onClose={() => setEditing('')} />}
      </li>; })}</ul> : <Empty title={search ? '没有匹配的待备注来源' : '当前时段暂无待备注来源'} />}
      {(pageOffset > 0 || page.next_offset !== null) && <div className="suite-button-row">
        <button type="button" className="btn btn-secondary btn-sm" disabled={!showingCurrent || pageOffset === 0}
          onClick={() => { setEditing(''); setPosition({ page, offset: Math.max(0, pageOffset - pageSize) }); }}>上一页</button>
        <button type="button" className="btn btn-secondary btn-sm" disabled={!showingCurrent || page.next_offset === null}
          onClick={() => { if (page.next_offset !== null) { setEditing(''); setPosition({ page, offset: page.next_offset }); } }}>下一页</button>
      </div>}
    </>}
  </div>;
}

function DeviceRow({ row, instance, macEnabled, observations }: {
  row: ReturnType<typeof summarizeDevice>; instance: string; macEnabled: boolean; observations: Map<string, Observation>;
}) {
  const { device, warning, names, vendors, moved, profiles } = row;
  const [expanded, setExpanded] = useState(false);
  const { change } = useSourceDevices();
  const [panel, setPanel] = useState<'rename' | 'bind' | 'delete' | null>(null);
  const [draft, setDraft] = useState(device.name);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [inspectIp, setInspectIp] = useState('');
  const deviceId = device.device_id;
  const submit = async (action: DeviceAction) => {
    setBusy(true); setError('');
    try { await change(action); setPanel(null); setInspectIp(''); }
    catch (reason) { setError(errorText(reason)); }
    finally { setBusy(false); }
  };
  return <li className="source-device-group">
    <div className="source-device-group-head source-columns">
      <a className="source-name" href={diagnosticHash({ ...recordRoute, deviceId, deviceRevision: device.binding_revision })}>
        {device.name}</a>
      <div className="source-ips">
        {device.addresses.slice(0, 2).map(ip => <a key={ip} href={diagnosticHash({ ...recordRoute, source: ip })}><code>{ip}</code></a>)}
        {device.addresses.length > 2 && <span>另有 {device.addresses.length - 2} 个地址</span>}
        {!device.addresses.length && <span>未绑定 IP</span>}
      </div>
      <div className="source-identification">
        {profiles.length > 0 && <code>档案 {profiles[0]}{profiles.length > 1 && ' 等'}</code>}
        {names.length > 0 && <span><span className="source-sr">主机名 </span>{names.join('、')}</span>}
        {vendors.length > 0 && <span><span className="source-sr">地址特征或厂商 </span>{vendors.join('、')}</span>}
        {!profiles.length && !names.length && !vendors.length && <span className="source-missing">—</span>}
      </div>
      <div className="source-mac-state">
        {warning ? <strong>{warning}</strong> : device.macs.length
          ? <span className="source-confirmed">MAC 已确认{device.macs.length > 1 && ' × ' + device.macs.length}</span>
          : <span>{profiles.length ? '仅档案 MAC' : 'MAC 未确认'}</span>}
      </div>
      <button type="button" className="btn btn-ghost btn-sm source-manage" aria-expanded={expanded}
        aria-label={(expanded ? '收起 ' : '管理 ') + device.name} onClick={() => {
          if (expanded) { setInspectIp(''); if (panel === 'delete') setPanel(null); }
          setExpanded(!expanded);
        }}>
        {expanded ? '收起' : '管理'}<ChevronDown size={15} aria-hidden="true" /></button>
    </div>
    <div className="source-management" hidden={!expanded}>
      {moved.map(item => <Notice key={item.ip} tone="warning">近期在 <code>{item.ip}</code> 发现相同 MAC <code>{item.mac}</code>。
        请先核对是否为设备的新地址或双栈地址，再决定是否绑定。</Notice>)}
      <div className="suite-button-row">
        <button type="button" className="btn btn-secondary btn-sm" disabled={busy} aria-expanded={panel === 'rename'}
          onClick={() => { setDraft(device.name); setPanel(panel === 'rename' ? null : 'rename'); }}>编辑备注</button>
        <button type="button" className="btn btn-secondary btn-sm" disabled={busy} aria-expanded={panel === 'bind'}
          onClick={() => setPanel(panel === 'bind' ? null : 'bind')}>绑定地址</button>
        <button type="button" className="btn btn-ghost btn-sm source-remove" disabled={busy} aria-expanded={panel === 'delete'}
          onClick={() => setPanel(panel === 'delete' ? null : 'delete')}>删除设备</button>
      </div>
      {panel === 'rename' && <form className="source-device-editor" onSubmit={event => {
        event.preventDefault();
        if (draft.trim()) void submit({ action: 'rename', device_id: deviceId, name: draft });
      }}>
        <label>备注名称<input className="form-input" required maxLength={64} value={draft} onChange={event => setDraft(event.target.value)} /></label>
        <div className="suite-button-row"><button className="btn btn-primary btn-sm" disabled={busy || !draft.trim()}>保存备注</button>
          <button type="button" className="btn btn-secondary btn-sm" disabled={busy} onClick={() => setPanel(null)}>取消</button></div>
      </form>}
      {panel === 'bind' && <SourceDeviceEditor targetDeviceId={deviceId} onClose={() => setPanel(null)} />}
      {panel === 'delete' && <Notice tone="warning">删除「{device.name}」并解除 {device.addresses.length} 个 IP 绑定和 {device.macs.length} 项 MAC 确认？
        <div className="suite-button-row">
          <button type="button" className="btn btn-danger btn-sm" disabled={busy}
            onClick={() => void submit({ action: 'delete', device_id: deviceId, binding_revision: device.binding_revision,
              mac_revision: device.mac_revision })}>确认删除</button>
          <button type="button" className="btn btn-secondary btn-sm" disabled={busy} onClick={() => setPanel(null)}>取消</button>
        </div>
      </Notice>}
      <ul className="source-device-addresses">{device.addresses.map(ip => <li key={ip}>
        <a href={diagnosticHash({ ...recordRoute, source: ip })}><code>{ip}</code></a>
        {device.profile_macs?.[ip] && <><span>档案 MAC <code>{device.profile_macs[ip]}</code></span>
          <button type="button" className="btn btn-ghost btn-sm" disabled={busy}
            onClick={() => void submit({ action: 'forget_profile', device_id: deviceId, ip, mac: device.profile_macs![ip] })}>移除档案 MAC</button></>}
        <button type="button" className="btn btn-secondary btn-sm" disabled={busy}
          onClick={() => void submit({ action: 'unbind', ip, device_id: deviceId })}>解绑</button>
        {macEnabled && <button type="button" className="btn btn-secondary btn-sm" aria-expanded={inspectIp === ip} disabled={busy}
          onClick={() => { setError(''); setInspectIp(inspectIp === ip ? '' : ip); }}>查看 MAC</button>}
        <ObservationInfo item={observations.get(sourceAddressKey(ip))} manual={device.name} />
        {macEnabled && inspectIp === ip && <SourceMacLookup key={ip} instance={instance} ip={ip} busy={busy}
          onConfirm={evidence => void submit({ action: 'confirm_mac', device_id: deviceId, ip,
            scope: evidence.scope, mac: evidence.mac })} />}
      </li>)}</ul>
      {!!device.macs.length && <details className="suite-editor-help">
        <summary>已确认 MAC（{device.macs.length}）</summary>
        <ul className="source-device-addresses">{device.macs.map(item => <li key={item.scope + '/' + item.mac}>
          <code>{item.mac}</code><span>{item.scope.split('@')[0]}</span>
          <button type="button" className="btn btn-secondary btn-sm" disabled={busy}
            onClick={() => void submit({ action: 'forget_mac', device_id: deviceId, ...item })}>解除确认</button>
        </li>)}</ul>
      </details>}
      {!device.addresses.length && !device.legacy_ip && <p className="suite-note">暂无绑定 IP</p>}
      {device.legacy_ip && <div className="suite-button-row">
        <span className="suite-note">旧备注地址 <code>{device.legacy_ip}</code> 待确认归属。</span>
        <button type="button" className="btn btn-secondary btn-sm" disabled={busy} onClick={() => {
          if (device.legacy_ip) void submit({ action: 'discard_legacy', device_id: deviceId, legacy_ip: device.legacy_ip });
        }}>移除旧地址</button>
      </div>}
      {error && <Notice tone="error">{error}</Notice>}
    </div>
  </li>;
}

type View = 'devices' | 'pending' | 'settings';

export default function SourceDevices() {
  const { caps } = useSuiteConfig();
  const { groups, error, loaded, reload, allowed } = useSourceDevices();
  const [view, setView] = useState<View>('devices');
  const [adding, setAdding] = useState(false);
  const [saved, setSaved] = useState('');
  const [search, setSearch] = useState('');
  const [filter, setFilter] = useState('all');
  const [page, setPage] = useState(1);
  const [macSettings, setMacSettings] = useState<SourceMacSettings>();
  const instance = caps?.instance_id ?? '';
  const canObserve = !!caps?.features.query_recording;
  const active = canObserve ? view : 'devices';
  const observed = useSourceObservations(canObserve ? instance : '', macSettings?.revision, groups);
  const pending = usePendingPage(canObserve ? instance : '', macSettings?.revision);
  const macEnabled = canObserve && macSettings?.instance_id === instance && macSettings.available && !!macSettings.interfaces.length;
  const term = search.trim().toLowerCase();
  const rows = useMemo(() => {
    const byMac = recentMacs(observed.byIp);
    return groups.map(device => summarizeDevice(device, observed.byIp, byMac));
  }, [groups, observed.byIp]);
  const reviewCount = rows.filter(row => row.warning).length;
  const matches = rows.filter(({ device, warning, searchable }) => searchable.includes(term)
    && (filter === 'all' || (filter === 'review' && warning) || (filter === 'unbound' && !device.addresses.length)
      || (filter === 'confirmed' && device.macs.length)));
  const pagination = pageWindow(matches.length, page);
  if (pagination.page !== page) setPage(pagination.page);
  if (!allowed) return <Notice tone="warning">管理来源设备需要配置权限。</Notice>;
  return <Section title="来源设备" icon={Network} subtitle="点击设备名或 IP 查看查询记录"
    actions={<button type="button" className="btn btn-primary source-add" aria-expanded={adding && active === 'devices'}
      onClick={() => { setView('devices'); setSaved(''); setAdding(active !== 'devices' || !adding); }}>
      <Plus size={16} />添加设备</button>}>
    <div className="source-workspace">
      {canObserve && <div className="source-views" role="group" aria-label="来源设备视图">
        <button type="button" aria-pressed={active === 'devices'} onClick={() => setView('devices')}>
          已备注设备{loaded && <span>{groups.length}</span>}</button>
        <button type="button" aria-pressed={active === 'pending'} onClick={() => setView('pending')}>
          待备注来源{pending.showingCurrent && pending.page && !pending.search &&
            <span title={'最近 ' + pending.hours + ' 小时'}>{pending.page.total}</span>}</button>
        <button type="button" aria-pressed={active === 'settings'} onClick={() => setView('settings')}>
          <Settings2 size={15} />识别设置</button>
      </div>}
      {error && <Notice tone="error">{error} <button type="button" className="btn btn-secondary btn-sm" onClick={reload}>重试</button></Notice>}
      {canObserve && observed.error && active !== 'settings' && <Notice tone="error">自动观测读取失败。{observed.error}
        <button type="button" className="btn btn-secondary btn-sm" onClick={observed.reload}>重试</button></Notice>}
      <div hidden={active !== 'devices'}>
        <DeviceImport key={instance} instance={instance} onSaved={() => {
          setAdding(false); setSaved(''); setSearch(''); setPage(1); setFilter('all');
        }} />
        {adding && <div className="source-add-form"><h3>手动添加来源</h3><SourceDeviceEditor onClose={() => setAdding(false)}
          onSaved={ip => { setFilter('all'); setPage(1); setSearch(ip); setSaved(ip); }} /></div>}
        {saved && <p className="suite-note" role="status">已保存 {saved} 的设备信息。
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => { setSaved(''); setSearch(''); }}>显示全部</button></p>}
        <div className="source-toolbar">
          <label className="source-device-search"><Search size={16} aria-hidden="true" />
            <input type="search" className="form-input" value={search} aria-label="搜索已备注设备" placeholder="搜索备注、IP、MAC、主机名或厂商"
              onChange={event => { setSaved(''); setSearch(event.target.value); setPage(1); }} /></label>
          <select className="form-select" value={filter} aria-label="筛选设备" onChange={event => { setSaved(''); setFilter(event.target.value); setPage(1); }}>
            <option value="all">全部设备</option><option value="review">待核对（{reviewCount}）</option>
            <option value="confirmed">已确认 MAC</option><option value="unbound">未绑定 IP</option>
          </select>
          <button type="button" className="btn btn-ghost" onClick={reload}>
            <RefreshCw size={15} />刷新</button>
        </div>
        {reviewCount > 0 && filter !== 'review' && <button type="button" className="btn btn-ghost btn-sm source-review"
          onClick={() => { setSaved(''); setFilter('review'); setSearch(''); setPage(1); }}>{reviewCount} 台设备待核对 · 查看</button>}
        {matches.length ? <>
          <div className="source-columns source-column-labels" aria-hidden="true">
            <span>设备备注</span><span>绑定 IP</span><span>档案 / 主机名 / 厂商</span><span>MAC 关联</span><span>操作</span>
          </div>
          <ul className="source-device-list">{matches.slice(pagination.start, pagination.end).map(row =>
            <DeviceRow key={row.device.device_id} row={row} instance={instance} macEnabled={macEnabled} observations={observed.byIp} />)}</ul>
        </> : !loaded ? !error && <Empty title="正在读取来源设备" />
          : term || filter !== 'all' ? <Empty title={observed.error ? '观测暂不可用，当前仅检索已保存的信息' : '没有匹配的来源设备'}>
            <button type="button" className="btn btn-ghost" onClick={() => { setSearch(''); setFilter('all'); setPage(1); }}>清除筛选</button>
          </Empty> : <Empty title="尚无来源设备备注" icon={Network}>
            {canObserve ? <button type="button" className="btn btn-ghost" onClick={() => setView('pending')}>查看待备注来源</button> : '点击添加设备，绑定来源 IP。'}
          </Empty>}
        <ListPagination window={pagination} onPage={setPage} label="已备注设备分页" />
      </div>
      {canObserve && <>
        <div hidden={active !== 'pending'}><PendingList state={pending} observations={observed.byIp} /></div>
        <div hidden={active !== 'settings'} className="source-settings">
          <SourceMacSettingsPanel key={'settings-' + instance} instance={instance} onSettings={setMacSettings} />
          <ObservationPanel key={instance} instance={instance} settings={observed.value?.settings} hasLinks={macEnabled}
            error={observed.error} reload={observed.reload} />
        </div>
      </>}
    </div>
  </Section>;
}
