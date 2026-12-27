import { useEffect, useMemo, useState } from 'react';
import { Network } from 'lucide-react';
import { diagnosticHash, parseDiagnosticRoute } from '../diagnosticRoute';
import { pendingSources, sourceAddressKey, useSourceDevices } from '../sourceDevices';
import type { DeviceAction, PendingSources, SourceDevice, SourceMacSettings } from '../sourceDevices';
import { useSourceObservations } from '../useSourceObservations';
import { ObservationInfo, ObservationPanel } from './SourceObservations';
import type { Observation } from '../sourceDevices';
import { ApiError, errorText, when } from '../suiteApi';
import { useSuiteConfig } from '../suiteContext';
import { Empty, Notice, Section } from './SuiteUI';
import { MacEvidenceText, SourceMacLookup, SourceMacSettingsPanel } from './SourceMacControls';
import ListPagination from './ListPagination';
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

export function SourceDeviceEditor({ address, name = '', onClose, draft: controlledDraft, targetDeviceId, revalidating }: {
  address?: string; name?: string; onClose?: () => void; targetDeviceId?: string;
  draft?: { value: string; onChange: (value: string) => void };
  revalidating?: boolean;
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
      <button type="submit" className="btn btn-secondary btn-sm" disabled={busy || revalidating || !loaded || !source || (needsName && !draft.trim())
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

function PendingList({ instance, macRevision, observations }: { instance: string; macRevision?: string; observations: Map<string, Observation> }) {
  const { groups, catalogRevision, loaded, change, reload } = useSourceDevices();
  const [hours, setHours] = useState(1);
  const [draft, setDraft] = useState('');
  const [search, setSearch] = useState('');
  const [position, setPosition] = useState<PendingPosition | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [editing, setEditing] = useState('');
  const [binding, setBinding] = useState('');
  const [bindingError, setBindingError] = useState('');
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
  const key = query + '@' + refresh + '@' + (macRevision ?? '');
  const current = result?.key === key && result.groups === groups ? result : undefined;
  const page = result?.page;
  const showingCurrent = !!current && !current.error;
  const pageOffset = result?.offset ?? 0;
  useEffect(() => {
    if (!loaded) return;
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
  const firstPage = () => { setPosition(null); setEditing(''); setBindingError(''); setRefresh(value => value + 1); };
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
    <h3>待备注来源</h3>
    <form className="source-device-editor" onSubmit={event => { event.preventDefault(); setSearch(draft.trim()); firstPage(); }}>
      <label>统计范围<select className="form-select" value={hours} onChange={event => { setHours(Number(event.target.value)); firstPage(); }}>
        <option value={1}>最近 1 小时</option><option value={24}>最近 24 小时</option>
      </select></label>
      <label>搜索来源 IP<input type="search" value={draft} maxLength={45} className="form-input"
        onChange={event => setDraft(event.target.value)} /></label>
      <div className="suite-button-row"><button type="submit" className="btn btn-secondary btn-sm">搜索</button>
        <button type="button" className="btn btn-secondary btn-sm" onClick={firstPage}>刷新来源</button></div>
    </form>
    {current?.error && <Notice tone="error">{current.error}{page && '。以下为上次结果。'}</Notice>}
    {bindingError && <Notice tone="error">{bindingError}</Notice>}
    {loaded && !current && <p role="status">正在读取待备注来源…{page && '以下为上次结果。'}</p>}
    {page && <>
      <p className="suite-note">{page.total.toLocaleString()} 个来源 · {when(page.start)} – {when(page.end)}
        {page.coverage === 'partial' ? ' · 部分覆盖' : page.coverage === 'unknown' ? ' · 覆盖未知' : ' · 覆盖完整'}</p>
      {!page.status.enabled && <Notice>查询记录已关闭。<a href="#/diagnostics?tab=records&manage=1">管理采集</a></Notice>}
      {page.history_changed && <p className="suite-note">该时段的较早记录可能已清理，可以刷新来源重查。</p>}
      {page.items.length ? <ul className="source-device-list">{page.items.map(item => {
        const observation = observations.get(sourceAddressKey(item.ip));
        const suggested = observation?.name?.split('.')[0];
        return <li key={item.ip}>
        <div><a href={diagnosticHash({ ...recordRoute, source: item.ip, start: page.start, end: page.end, snapshot: page.snapshot })}>
          <code>{item.ip}</code></a>
          <span className="suite-note">{item.count.toLocaleString()} 次查询 · 最近 {when(item.last_seen)}</span></div>
        <button type="button" className="btn btn-secondary btn-sm" aria-expanded={editing === item.ip} disabled={!showingCurrent}
          onClick={() => setEditing(editing === item.ip ? '' : item.ip)}>添加备注</button>
        <ObservationInfo item={observation} />
        {suggested && !item.mac_hint && !observation?.changed && !observation?.confirmed_name && <button type="button"
          className="btn btn-secondary btn-sm" disabled={!showingCurrent || !!binding}
          onClick={() => void adopt(item.ip, suggested)}>采用「{suggested}」</button>}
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

function DeviceRow({ device, instance, macEnabled, observations }: {
  device: SourceDevice; instance: string; macEnabled: boolean; observations: Map<string, Observation>;
}) {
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
    <div className="source-device-group-head">
      <a href={diagnosticHash({ ...recordRoute, deviceId, deviceRevision: device.binding_revision })}>{device.name}</a>
      <div className="suite-button-row">
        <button type="button" className="btn btn-secondary btn-sm" disabled={busy} aria-expanded={panel === 'rename'}
          onClick={() => { setDraft(device.name); setPanel(panel === 'rename' ? null : 'rename'); }}>编辑备注</button>
        <button type="button" className="btn btn-secondary btn-sm" disabled={busy} aria-expanded={panel === 'bind'}
          onClick={() => setPanel(panel === 'bind' ? null : 'bind')}>绑定地址</button>
        <button type="button" className="btn btn-secondary btn-sm" disabled={busy} aria-expanded={panel === 'delete'}
          onClick={() => setPanel(panel === 'delete' ? null : 'delete')}>删除设备</button>
      </div>
    </div>
    <ul className="source-device-addresses">{device.addresses.map(ip => <li key={ip}>
      <a href={diagnosticHash({ ...recordRoute, source: ip })}><code>{ip}</code></a>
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
    {panel === 'rename' && <form className="source-device-editor" onSubmit={event => {
      event.preventDefault();
      if (draft.trim()) void submit({ action: 'rename', device_id: deviceId, name: draft });
    }}>
      <label>备注名称<input className="form-input" required maxLength={64} value={draft} onChange={event => setDraft(event.target.value)} /></label>
      <div className="suite-button-row"><button className="btn btn-secondary btn-sm" disabled={busy || !draft.trim()}>保存备注</button>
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
    {error && <Notice tone="error">{error}</Notice>}
  </li>;
}

export default function SourceDevices() {
  const { caps } = useSuiteConfig();
  const { groups, error, loaded, reload, allowed } = useSourceDevices();
  const [search, setSearch] = useState('');
  const [page, setPage] = useState(1);
  const [macSettings, setMacSettings] = useState<SourceMacSettings>();
  const instance = caps?.instance_id ?? '';
  const observed = useSourceObservations(caps?.features.query_recording ? instance : '', macSettings?.revision);
  const macEnabled = macSettings?.instance_id === instance && macSettings.available && !!macSettings.interfaces.length;
  const term = search.trim().toLowerCase();
  const matches = useMemo(() => term ? groups.filter(device => device.name.toLowerCase().includes(term)
    || device.addresses.some(ip => ip.includes(term)) || device.legacy_ip?.toLowerCase().includes(term)
    || device.macs.some(item => item.mac.includes(term))) : groups, [groups, term]);
  const pagination = pageWindow(matches.length, page);
  if (pagination.page !== page) setPage(pagination.page);
  if (!allowed) return <Notice tone="warning">管理来源设备需要配置权限。</Notice>;
  return <Section title="设备备注与地址绑定" icon={Network}>
    <p className="suite-note">将 DNS 入口观察到的 IPv4 和 IPv6 地址关联到设备。路由器代转时，查询可能共用一个来源地址。</p>
    {error && <Notice tone="error">{error} <button type="button" className="btn btn-secondary btn-sm" onClick={reload}>重试</button></Notice>}
    {caps?.features.query_recording && <>
      <SourceMacSettingsPanel key={'settings-' + instance} instance={instance} onSettings={setMacSettings} />
      <ObservationPanel key={instance} instance={instance} settings={observed.value?.settings} hasLinks={macEnabled}
        error={observed.error} reload={observed.reload} />
      <PendingList observations={observed.byIp} key={'pending-' + instance} instance={instance} macRevision={macSettings?.revision} />
    </>}
    <div className="source-device-section">
      <h3>已备注设备</h3>
      <details className="suite-editor-help"><summary>手动添加来源</summary><SourceDeviceEditor /></details>
      <label className="source-device-search">搜索备注、IP 或 MAC<input type="search" className="form-input" value={search}
        onChange={event => { setSearch(event.target.value); setPage(1); }} /></label>
      {matches.length ? <ul className="source-device-list">{matches.slice(pagination.start, pagination.end).map(device => <DeviceRow key={device.device_id} device={device}
        instance={instance} macEnabled={macEnabled} observations={observed.byIp} />)}</ul>
        : <Empty title={loaded ? term ? '没有匹配的来源设备' : '尚无来源设备备注' : '正在读取来源设备'} />}
      <ListPagination window={pagination} onPage={setPage} label="已备注设备分页" />
    </div>
  </Section>;
}
