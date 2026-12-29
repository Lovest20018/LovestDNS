import { useEffect, useState } from 'react';
import { lookupSourceMac, sourceMacSettings } from '../sourceDevices';
import type { MacEvidence, MacLookup, SourceMacSettings } from '../sourceDevices';
import { errorText, when } from '../suiteApi';
import { Notice } from './SuiteUI';

const STATES = { reachable: '可达', stale: '缓存待刷新', delay: '等待邻居确认', probe: '正在确认', permanent: '静态邻居' };
const NO_EVIDENCE = {
  recording_off: '开启查询记录后可读取近期来源的 MAC。',
  no_interfaces: '请在「识别设置」中选择直连局域网接口。',
  no_recent_query: '该 IP 近期没有查询记录。请让设备发起一次 DNS 查询后重试。',
  query_before_neighbor: '邻居记录已更新。请让当前设备发起一次 DNS 查询后重试。',
  unavailable: '当前部署或邻居表暂不提供 MAC 证据。',
  no_evidence: '当前没有适用的直连邻居证据。',
  ambiguous_interface: '此 IP 对应多个接口，无法确认查询来自哪个 LAN。',
  shared_or_gateway: '邻居表显示该 MAC 可能由网关、代理或多个 IPv4 地址共用，无法确认设备归属。',
  observed: '',
};

export function MacEvidenceText({ value }: { value: MacEvidence }) {
  return <span className="suite-note"><code>{value.mac}</code> · {value.interface} · {STATES[value.state]}
    {value.confirmed_age !== null && value.confirmed_age <= 300 && ' · ' + Math.round(value.confirmed_age) + ' 秒前确认'}
    {value.local_admin && ' · 本地管理 MAC，可能为私有地址'}</span>;
}

export function SourceMacLookup({ instance, ip, busy, onConfirm }: { instance: string; ip: string; busy: boolean;
  onConfirm: (evidence: MacEvidence) => void }) {
  const [result, setResult] = useState<MacLookup>();
  const [error, setError] = useState('');
  const [fetching, setFetching] = useState(true);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    void lookupSourceMac(instance, ip, controller.signal).then(value => {
      if (!controller.signal.aborted) setResult(value);
    }).catch(reason => {
      if (!controller.signal.aborted) setError(errorText(reason));
    }).finally(() => {
      if (!controller.signal.aborted) setFetching(false);
    });
    return () => controller.abort();
  }, [instance, ip, revision]);
  const evidence = result?.evidence;
  return <div className="source-mac-lookup">
    {fetching && <p role="status">正在读取 MAC 证据…</p>}
    {error && <Notice tone="error">{error}</Notice>}
    {result && (evidence ? <>
      <MacEvidenceText value={evidence} />
      <p className="suite-note">最近查询 {when(evidence.last_query)}{!evidence.confirmable && ' · 等待可达证据'}</p>
    </> : <p className="suite-note">{NO_EVIDENCE[result.status]}</p>)}
    <div className="suite-button-row">
      {evidence?.confirmable && <button type="button" className="btn btn-secondary btn-sm" disabled={busy || fetching}
        onClick={() => onConfirm(evidence)}>确认此 MAC</button>}
      <button type="button" className="btn btn-secondary btn-sm" disabled={busy || fetching} onClick={() => {
        setResult(undefined); setError(''); setFetching(true); setRevision(value => value + 1);
      }}>重读证据</button>
    </div>
  </div>;
}

export function SourceMacSettingsPanel({ instance, onSettings }: { instance: string;
  onSettings: (value: SourceMacSettings) => void }) {
  const [settings, setSettings] = useState<SourceMacSettings>();
  const [selection, setSelection] = useState<string[]>([]);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    void sourceMacSettings(instance, { signal: controller.signal }).then(value => {
      if (!controller.signal.aborted) { setSettings(value); setSelection(value.interfaces); onSettings(value); }
    }).catch(reason => {
      if (!controller.signal.aborted) setError(errorText(reason));
    });
    return () => controller.abort();
  }, [instance, onSettings, refresh]);
  const save = async () => {
    if (!settings || busy) return;
    setBusy(true); setError(''); setNotice('');
    try {
      const value = await sourceMacSettings(instance, { method: 'PUT', body: JSON.stringify({
        interfaces: selection, revision: settings.revision,
      }) });
      setSettings(value); setSelection(value.interfaces); onSettings(value);
      setNotice('MAC 建议设置已保存');
    } catch (reason) {
      setError(errorText(reason));
    } finally { setBusy(false); }
  };
  const links = [...new Set([...(settings?.links ?? []), ...(settings?.interfaces ?? [])])].sort();
  return <section className="source-mac-settings">
    <h3>MAC 关联建议{settings && <span>{settings.interfaces.length ? '已选择 ' + settings.interfaces.length + ' 个接口' : '未启用'}</span>}</h3>
    <p className="suite-note">选择终端直连的局域网接口。系统根据邻居表为近期查询的 IP 推荐设备，由你确认关联。路由器代查时，多个终端可能共用同一来源。</p>
    {error && <Notice tone="error">{error}</Notice>}
    {notice && <p role="status">{notice}</p>}
    {settings ? <form onSubmit={event => { event.preventDefault(); void save(); }}>
      {!settings.available && <p className="suite-note">当前没有可读取的局域网接口。已选接口仍可取消。</p>}
      <fieldset disabled={busy} className="source-mac-interfaces">
        <legend>受信任的局域网接口</legend>
        {links.map(name => {
          const prefixes = Object.hasOwn(settings.link_networks, name) ? settings.link_networks[name] : [];
          return <label key={name}><input type="checkbox" checked={selection.includes(name)} onChange={event =>
            setSelection(current => event.target.checked ? [...current, name] : current.filter(link => link !== name))} />
            <span><code>{name}</code>{!settings.links.includes(name) && '（当前不可用）'}
              {!!prefixes.length && <small className="suite-note">{prefixes.join(' · ')}</small>}</span></label>;
        })}
        {!links.length && <span className="suite-note">暂无可选接口</span>}
      </fieldset>
      <div className="suite-button-row">
        <button className="btn btn-primary btn-sm" disabled={busy || [...selection].sort().join() === settings.interfaces.join()}>保存 MAC 设置</button>
        <button type="button" className="btn btn-secondary btn-sm" disabled={busy} onClick={() => {
          setError(''); setNotice(''); setRefresh(value => value + 1);
        }}>刷新接口</button>
      </div>
    </form> : <button type="button" className="btn btn-secondary btn-sm" onClick={() => {
      setError(''); setRefresh(value => value + 1);
    }}>读取接口</button>}
  </section>;
}
