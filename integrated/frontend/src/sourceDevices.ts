import { useCallback, useEffect, useSyncExternalStore } from 'react';
import { ApiError, errorText, suiteFetch } from './suiteApi.ts';
import { recordingValid } from './queryRecords.ts';
import type { QueryRecording } from './queryRecords';
import { useSuiteConfig } from './suiteContext';

export type SourceMac = { scope: string; mac: string };
export type MacEvidence = SourceMac & { interface: string; state: 'reachable' | 'stale' | 'delay' | 'probe' | 'permanent';
  confirmed_age: number | null; last_query: number; local_admin: boolean; confirmable: boolean };
export type SourceMacSettings = { instance_id: string; available: boolean; links: string[];
  link_networks: Record<string, string[]>; interfaces: string[]; revision: string };
export type MacLookup = { instance_id: string; status: 'recording_off' | 'no_interfaces' | 'no_recent_query' | 'unavailable'
  | 'no_evidence' | 'ambiguous_interface' | 'shared_or_gateway' | 'query_before_neighbor' | 'observed'; evidence: MacEvidence | null };
export type SourceDevice = { device_id: string; name: string; addresses: string[]; binding_revision: string;
  legacy_ip: string | null; macs: SourceMac[]; mac_revision: string; profile_macs?: Record<string, string> };
export type ImportOptions = { text: string; overwrite: boolean; fill_mac: boolean };
export type ImportPreview = { instance_id: string; token: string; rows: {
  line: number; ip: string; name: string; mac: string; current: string;
  status: 'create' | 'fill' | 'rename' | 'skip' | 'conflict'; error?: string; save_mac?: boolean;
}[] };
export type DeviceAction =
  | ({ action: 'import'; token: string } & ImportOptions)
  | { action: 'forget_profile'; device_id: string; ip: string; mac: string }
  | { action: 'create'; ip: string; name: string; previous_device_id: string | null; allow_duplicate: boolean }
  | { action: 'bind'; ip: string; device_id: string; previous_device_id: string | null }
  | { action: 'rename'; device_id: string; name: string }
  | { action: 'unbind'; ip: string; device_id: string }
  | { action: 'delete'; device_id: string; binding_revision: string; mac_revision: string }
  | { action: 'discard_legacy'; device_id: string; legacy_ip: string }
  | ({ action: 'confirm_mac' | 'accept_mac'; device_id: string; ip: string } & SourceMac)
  | ({ action: 'forget_mac'; device_id: string } & SourceMac);
export type PendingSource = { ip: string; count: number; last_seen: number;
  mac_hint?: MacEvidence & { device_id: string; name: string } };
export type PendingSources = { instance_id: string; status: QueryRecording; start: number; end: number; snapshot: number;
  catalog_revision: string; total: number; coverage: 'complete' | 'partial' | 'unknown'; history_changed: boolean;
  next_offset: number | null; items: PendingSource[] };
type Snapshot = { groups: SourceDevice[]; owners: Record<string, SourceDevice>; catalogRevision: string; error: string; loaded: boolean };
type Entry = { snapshot: Snapshot; pending?: Promise<void>; writes: Promise<unknown>; generation: number };
const empty: Snapshot = { groups: [], owners: {}, catalogRevision: '', error: '', loaded: false };
const idPattern = /^[a-f0-9]{32}$/;
const revisionPattern = /^[a-f0-9]{64}$/;
const interfacePattern = /^[a-zA-Z0-9_][a-zA-Z0-9_.:-]{0,14}$/;
const scopePattern = /^[a-zA-Z0-9_][a-zA-Z0-9_.:-]{0,14}@[a-f0-9]{12}$/;
const macPattern = /^(?:[a-f0-9]{2}:){5}[a-f0-9]{2}$/;
const neighborStates = ['reachable', 'stale', 'delay', 'probe', 'permanent'];
const lookupStatuses = ['recording_off', 'no_interfaces', 'no_recent_query', 'unavailable', 'no_evidence',
  'ambiguous_interface', 'shared_or_gateway', 'query_before_neighbor', 'observed'];
const number = (value: number) => Number.isFinite(value) && value >= 0;
function macValid(value: SourceMac) {
  return !!value && scopePattern.test(value.scope) && macPattern.test(value.mac);
}
function evidenceValid(value: MacEvidence) {
  return macValid(value) && interfacePattern.test(value.interface) && neighborStates.includes(value.state)
    && (value.confirmed_age === null || number(value.confirmed_age)) && number(value.last_query)
    && typeof value.local_admin === 'boolean' && typeof value.confirmable === 'boolean';
}
const entries = new Map<string, Entry>();
const listeners = new Set<() => void>();
const emit = () => listeners.forEach(listener => listener());
const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
};
export function clearSourceDevices() { entries.clear(); emit(); }

export function sourceAddressKey(address: string): string {
  const value = address.trim();
  if (!value.includes(':') || !/^[0-9a-f:.]+$/i.test(value)) return value;
  try {
    const ipv6 = new URL('http://[' + value + ']/').hostname.slice(1, -1);
    const mapped = /^::ffff:([a-f0-9]+):([a-f0-9]+)$/.exec(ipv6);
    if (!mapped) return ipv6;
    const high = Number.parseInt(mapped[1], 16), low = Number.parseInt(mapped[2], 16);
    return [high >> 8, high & 255, low >> 8, low & 255].join('.');
  } catch {
    return value;
  }
}

async function request(instance: string, init?: RequestInit): Promise<Snapshot> {
  const result = await suiteFetch<{ instance_id: string; groups: SourceDevice[]; catalog_revision: string }>('/api/v1/source-devices/groups', init);
  if (result.instance_id !== instance || !revisionPattern.test(result.catalog_revision) || !Array.isArray(result.groups)
    || !result.groups.every(group => group && idPattern.test(group.device_id) && typeof group.name === 'string'
      && revisionPattern.test(group.binding_revision) && (group.legacy_ip === null || typeof group.legacy_ip === 'string')
      && Array.isArray(group.addresses) && group.addresses.every(ip => typeof ip === 'string')
      && (!group.profile_macs || Object.entries(group.profile_macs).every(([ip, mac]) =>
        group.addresses.includes(ip) && macPattern.test(mac)))
      && revisionPattern.test(group.mac_revision) && Array.isArray(group.macs) && group.macs.every(macValid))) {
    throw new Error('来源设备响应无效或实例已变化');
  }
  return { groups: result.groups,
    owners: Object.fromEntries(result.groups.flatMap(group => group.addresses.map(ip => [ip, group]))),
    catalogRevision: result.catalog_revision, error: '', loaded: true };
}

export async function previewImport(instance: string, options: ImportOptions) {
  const value = await suiteFetch<ImportPreview>('/api/v1/source-devices/groups', {
    method: 'POST', body: JSON.stringify({ ...options, action: 'import', token: null }),
  });
  if (value.instance_id !== instance || !revisionPattern.test(value.token) || !Array.isArray(value.rows)) {
    throw new Error('导入预览无效或实例已变化');
  }
  return value;
}

export function deviceCsv(groups: SourceDevice[]) {
  const quote = (cell: string) => '"' + cell.replace(/^['=+@-]/, "'$&").replaceAll('"', '""') + '"';
  const rows = groups.flatMap(group => group.addresses.map(ip => {
    const confirmed = group.macs.length === 1 && group.addresses.length === 1 ? group.macs[0].mac : '';
    return [ip, group.profile_macs?.[ip] ?? confirmed, group.name].map(quote).join(',');
  }));
  return '\ufeffIP,MAC,备注\r\n' + rows.join('\r\n');
}

export async function pendingSources(instance: string, params: URLSearchParams, signal: AbortSignal): Promise<PendingSources> {
  const value = await suiteFetch<PendingSources>('/api/v1/source-devices/pending?' + params, { signal });
  if (value.instance_id !== instance || !recordingValid(value.status) || !revisionPattern.test(value.catalog_revision)
    || ![value.start, value.end, value.snapshot, value.total].every(number)
    || !['complete', 'partial', 'unknown'].includes(value.coverage) || typeof value.history_changed !== 'boolean'
    || !(value.next_offset === null || number(value.next_offset))
    || !Array.isArray(value.items) || !value.items.every(item => item && typeof item.ip === 'string'
      && number(item.count) && number(item.last_seen) && (item.mac_hint === undefined || (evidenceValid(item.mac_hint)
        && idPattern.test(item.mac_hint.device_id) && typeof item.mac_hint.name === 'string')))) {
    throw new Error('待备注来源响应无效或实例已变化');
  }
  return value;
}

export async function sourceMacSettings(instance: string, init?: RequestInit): Promise<SourceMacSettings> {
  const value = await suiteFetch<SourceMacSettings>('/api/v1/source-devices/mac', init);
  if (value.instance_id !== instance || typeof value.available !== 'boolean' || !revisionPattern.test(value.revision)
    || ![value.links, value.interfaces].every(list => Array.isArray(list) && list.every(name => interfacePattern.test(name)))
    || !value.link_networks || typeof value.link_networks !== 'object' || Array.isArray(value.link_networks)
    || !Object.entries(value.link_networks).every(([name, prefixes]) => value.links.includes(name)
      && Array.isArray(prefixes) && prefixes.every(prefix => typeof prefix === 'string'))) {
    throw new Error('MAC 建议设置响应无效或实例已变化');
  }
  return value;
}

export async function lookupSourceMac(instance: string, ip: string, signal: AbortSignal): Promise<MacLookup> {
  const params = new URLSearchParams({ ip });
  const value = await suiteFetch<MacLookup>('/api/v1/source-devices/mac/evidence?' + params, { signal });
  if (value.instance_id !== instance || !lookupStatuses.includes(value.status)
    || (value.status === 'observed' ? !value.evidence || !evidenceValid(value.evidence) : value.evidence !== null)) {
    throw new Error('MAC 观测响应无效或实例已变化');
  }
  return value;
}

function entryFor(key: string): Entry {
  const current = entries.get(key);
  if (current) return current;
  const entry = { snapshot: empty, writes: Promise.resolve(), generation: 0 };
  entries.set(key, entry);
  return entry;
}

function load(key: string, instance: string) {
  const entry = entryFor(key);
  if (entry.pending) return;
  const generation = entry.generation;
  const publish = (snapshot: Snapshot) => {
    if (entries.get(key) !== entry || entry.generation !== generation) return;
    entry.snapshot = snapshot;
    emit();
  };
  entry.pending = request(instance).then(publish)
    .catch(error => publish({ ...entry.snapshot, error: errorText(error) }))
    .finally(() => { entry.pending = undefined; });
}

export function useSourceDevices() {
  const { caps } = useSuiteConfig();
  const instance = caps?.instance_id ?? '';
  const key = instance ?? '';
  const snapshot = useSyncExternalStore(subscribe, () => entries.get(key)?.snapshot ?? empty);
  useEffect(() => {
    if (key && !entries.get(key)?.snapshot.loaded) load(key, instance);
  }, [key, instance]);
  const reload = useCallback(() => { if (key) load(key, instance); }, [key, instance]);
  return {
    ...snapshot,
    allowed: !!key,
    reload,
    change: async (action: DeviceAction) => {
      if (!key) throw new Error('需要管理权限');
      const entry = entryFor(key);
      const write = entry.writes.then(async () => {
        if (entries.get(key) !== entry) throw new Error('实例会话已结束');
        ++entry.generation;
        try {
          const next = await request(instance, { method: 'POST', body: JSON.stringify(action) });
          if (entries.get(key) === entry) {
            ++entry.generation;
            entry.snapshot = next;
            emit();
          }
        } catch (error) {
          if (error instanceof ApiError && error.status === 409 && entries.get(key) === entry) {
            await entry.pending;
            load(key, instance);
          }
          throw error;
        }
      });
      entry.writes = write.catch(() => undefined);
      await write;
    },
  };
}

export type ObservationSettings = { enabled: boolean; server: string; port: number; revision: number };
export type Observation = {
  late_hint?: (SourceMac & { at: number }) | null;
  ip: string; mac: string | null; scope: string | null; local_admin: boolean; vendor: string | null;
  name: string | null; confirmed_name: string | null; first_seen: number; last_seen: number;
  pending: boolean; changed: boolean; history: { mac: string; at: number }[];
};
export type Observations = { instance_id: string; settings: ObservationSettings; items: Observation[] };

export async function readObservations(instance: string, init?: RequestInit) {
  const value = await suiteFetch<Observations>('/api/v1/source-devices/observations', init);
  const cfg = value.settings;
  if (value.instance_id !== instance || !cfg || typeof cfg.enabled !== 'boolean' || typeof cfg.server !== 'string'
    || !Number.isSafeInteger(cfg.revision) || !Number.isInteger(cfg.port) || cfg.port < 1 || cfg.port > 65535
    || !Array.isArray(value.items) || value.items.length > 512 || !value.items.every(row => row && typeof row.ip === 'string'
      && (row.mac === null ? row.scope === null : macPattern.test(row.mac) && scopePattern.test(row.scope ?? ''))
      && (!row.late_hint || (macValid(row.late_hint) && number(row.late_hint.at)))
      && [row.name, row.vendor, row.confirmed_name].every(x => x === null || typeof x === 'string')
      && [row.changed, row.pending, row.local_admin].every(x => typeof x === 'boolean')
      && number(row.first_seen) && number(row.last_seen) && Array.isArray(row.history) && row.history.length <= 10
      && row.history.every(x => x && macPattern.test(x.mac) && number(x.at)))) {
    throw new Error('来源观测响应无效或实例已变化');
  }
  return value;
}

export function observationLabel(item?: Observation, manual?: string, at?: number) {
  if (!item) return manual;
  const since = item.history[0]?.at ?? item.first_seen;
  if (at !== undefined && at < since) return item.history.length ? '历史地址 · 身份待核对' : manual;
  if (item.pending) return manual ? manual + ' · 变化待确认' : 'MAC 变化待确认';
  if (item.changed) return manual ? manual + ' · MAC 已变更' : 'MAC 已变更';
  const suggestion = item.confirmed_name || item.name || (item.local_admin ? '本地管理 MAC' : item.vendor);
  return manual || (suggestion ? '观测 · ' + suggestion : undefined);
}

export function recentMacs(observations: ReadonlyMap<string, Observation>, now = Date.now() / 1000) {
  const index = new Map<string, Observation[]>();
  for (const item of observations.values()) {
    if (!item.mac || item.pending || item.late_hint || now < item.last_seen || now - item.last_seen > 120) continue;
    const list = index.get(item.mac) ?? [];
    list.push(item);
    index.set(item.mac, list);
  }
  return index;
}

export function summarizeDevice(device: SourceDevice, observations: ReadonlyMap<string, Observation>,
  byMac = recentMacs(observations)) {
  const items = device.addresses.map(ip => observations.get(sourceAddressKey(ip)))
    .filter((item): item is Observation => !!item).sort((a, b) => b.last_seen - a.last_seen);
  const profiles = Object.values(device.profile_macs ?? {});
  const moved = [...new Set([...profiles, ...device.macs.map(m => m.mac)])].flatMap(mac =>
    (byMac.get(mac) ?? []).filter(item => !device.addresses.includes(item.ip)
      && (profiles.includes(mac) || device.macs.some(m => m.scope === item.scope && m.mac === mac))));
  const warning = items.some(item => item.changed) ? 'MAC 已变化'
    : moved.length ? '发现新地址'
    : items.some(item => item.late_hint) ? 'MAC 待复核'
    : items.some(item => item.pending) ? 'MAC 待确认'
    : items.some(item => item.confirmed_name && !device.macs.some(link => link.scope === item.scope && link.mac === item.mac)) ? '归属待核对'
    : device.legacy_ip ? '旧地址待确认' : '';
  const names = [...new Set(items.map(item => item.name).filter(Boolean))];
  const vendors = [...new Set(items.map(item => item.local_admin ? '本地管理 MAC' : item.vendor).filter(Boolean))];
  const searchable = [device.name, device.legacy_ip, ...device.addresses, ...device.macs.map(item => item.mac),
    ...names, ...vendors, ...profiles, ...moved.map(item => item.ip),
    ...items.flatMap(item => [item.mac, item.late_hint?.mac])].join(' ').toLowerCase();
  return { device, warning, names, vendors, searchable, moved, profiles };
}
