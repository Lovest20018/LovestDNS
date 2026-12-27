import { useState } from 'react';
import { readObservations } from '../sourceDevices';
import type { Observation, ObservationSettings } from '../sourceDevices';
import { errorText, when } from '../suiteApi';
import { Notice } from './SuiteUI';

export function ObservationPanel({ instance, settings, reload, error, hasLinks }: {
  instance: string; settings?: ObservationSettings; reload: () => void; error: string; hasLinks: boolean;
}) {
  const [draft, setDraft] = useState<ObservationSettings>();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [failure, setFailure] = useState('');
  const current = draft ?? settings;
  const save = async () => {
    if (busy || !draft) return;
    setBusy(true); setFailure(''); setMessage('');
    try {
      await readObservations(instance, { method: 'PUT', body: JSON.stringify(draft) });
      setDraft(undefined); setMessage('观测设置已保存'); reload();
    } catch (reason) { setFailure(errorText(reason)); }
    finally { setBusy(false); }
  };
  return <details className="suite-editor-help source-mac-settings">
    <summary>自动观测与名称建议 · {settings?.enabled ? '已开启' : '未开启'}</summary>
    <p className="suite-note">开启查询记录后，每 30 秒查看近期来源。仅在受信任接口记录 MAC，厂商匹配在本机完成。自动观测不会修改备注或绑定。</p>
    {current && <form onSubmit={event => { event.preventDefault(); void save(); }}>
      <label><input type="checkbox" checked={current.enabled} disabled={busy} onChange={event =>
        setDraft({ ...current, enabled: event.target.checked })} /> 保存自动观测</label>
      <div className="source-device-editor">
        <label>局域网 PTR 服务器（可选）<input className="form-input" placeholder="留空关闭反查" maxLength={45}
          disabled={busy} value={current.server} onChange={event => setDraft({ ...current, server: event.target.value })} /></label>
        <label>UDP 端口<input type="number" min={1} max={65535} required className="form-input" disabled={busy}
          value={current.port || ''} onChange={event => setDraft({ ...current, port: Number(event.target.value) })} /></label>
        <button className="btn btn-secondary btn-sm" disabled={busy || !draft}>保存观测设置</button>
      </div>
      <p className="suite-note">填入主路由的私网 IP 后，会向它发送近期私网来源的反向查询。关闭观测会停止采集并隐藏结果，历史最多保留 30 天。清空查询记录会同时清除观测历史。</p>
      {current.enabled && !hasLinks && <Notice>尚未选择受信任接口，无法记录 MAC。可在上方「MAC 关联建议」中选择。</Notice>}
    </form>}
    {(failure || error) && <Notice tone="error">{failure || error}</Notice>}
    {message && !draft && <p role="status">{message}</p>}
    <button type="button" className="btn btn-secondary btn-sm" disabled={busy} onClick={() => {
      setDraft(undefined); setFailure(''); setMessage(''); reload();
    }}>{draft ? '放弃修改并刷新' : '刷新观测'}</button>
  </details>;
}

export function ObservationInfo({ item, manual }: { item?: Observation; manual?: string }) {
  if (!item) return null;
  const warning = item.pending ? 'MAC 变化待确认' : item.changed ? 'MAC 已变更，请核对设备归属' : '';
  return <div className="source-observation">
    {warning && <strong>{warning}</strong>}
    {item.confirmed_name && item.confirmed_name !== manual && <span>已确认 MAC 对应「{item.confirmed_name}」</span>}
    {item.name && <span>PTR · {item.name}</span>}
    {item.local_admin ? <span>本地管理 MAC</span> : item.vendor && <span>厂商 · {item.vendor}</span>}
    <details>
      <summary>观测详情{item.history.length ? ' · ' + item.history.length + ' 次变化' : ''}</summary>
      {item.mac && <p>{item.scope?.split('@')[0]} · <code>{item.mac}</code>{item.pending && '（上次确认）'}</p>}
      <p>首次 {when(item.first_seen)} · 最近 {when(item.last_seen)}</p>
      {item.history.map(entry => <p key={entry.at}>{when(entry.at)} 前 · <code>{entry.mac}</code></p>)}
    </details>
  </div>;
}
