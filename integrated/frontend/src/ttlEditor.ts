export interface TtlRuleEntry {
  id: number;
  source?: string;
  signature?: string;
  domain: string;
  server: string;
  type: 'forward' | 'record' | 'cname';
  matchMode?: 'subdomain' | 'exact';
  record?: string;
}

export interface TtlRuleParseResult {
  entries: TtlRuleEntry[];
  visualSafe: boolean;
}

function validIp(value: string) {
  if (/^(?:0|[1-9]\d{0,2})(?:\.(?:0|[1-9]\d{0,2})){3}$/.test(value)) {
    return value.split('.').every(part => Number(part) <= 255);
  }
  if (!value.includes(':') || !/^[\da-f:.]+$/i.test(value)) return false;
  try { return !!new URL('http://[' + value + ']').hostname; } catch { return false; }
}

function validName(value: string) {
  const name = value.replace(/\.$/, '');
  return name.length <= 253 && name.split('.').every(label => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/i.test(label));
}

function validServer(value: string) {
  if (validIp(value)) return true;
  const match = value.match(/^(?:\[([a-f\d:.]+)\]|([\d.]+)):(\d+)$/i);
  return !!match && validIp(match[1] ?? match[2]) && Number(match[3]) > 0 && Number(match[3]) <= 65535;
}

export function ttlValidationError(entries: TtlRuleEntry[]) {
  for (const [index, row] of entries.entries()) {
    const label = '规则 ' + (index + 1);
    if (!validName(row.domain)) return label + ' 需要有效的匹配域名。';
    if (row.type === 'forward') {
      if (!row.server.split(',').every(server => validServer(server.trim()))) return label + ' 需要有效的 DNS 服务器 IP，可附带端口。';
    } else {
      const value = row.record ?? '';
      if (!validIp(value) && !(value.includes('.') && !/^[.\d]+$/.test(value) && validName(value))) {
        return label + ' 需要有效的 IP 地址或 CNAME 目标域名。';
      }
    }
  }
  return '';
}

export function parseTtlRules(content: string): TtlRuleParseResult {
  const entries: TtlRuleEntry[] = [];
  let visualSafe = true;
  const lines = content.split('\n');
  for (const [lineId, line] of lines.entries()) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    if (trimmed.startsWith('#')) continue;
    const id = lineId;
    const match = trimmed.match(/^([^@]*)(@{1,3})([^@]*)$/);
    if (!match) { visualSafe = false; continue; }
    const domain = match[1].trim();
    const value = match[3].trim();
    if (match[2] === '@') {
      entries.push({ id, domain, server: value, type: 'forward' });
    } else {
      const type = value.includes('.') && validName(value) && !/^[.\d]+$/.test(value) ? 'cname' : 'record';
      entries.push({ id, domain, server: '', type, matchMode: match[2] === '@@@' ? 'exact' : 'subdomain', record: value });
    }
  }
  return { entries: entries.map((entry) => ({ ...entry, source: lines[entry.id], signature: JSON.stringify([entry.domain, entry.server, entry.type, entry.matchMode, entry.record]) })), visualSafe };
}

export function serializeTtlRules(entries: TtlRuleEntry[], original: string, parsed = parseTtlRules(original)): string {
  const render = (e: TtlRuleEntry) => {
    if (e.source !== undefined && e.signature === JSON.stringify([e.domain, e.server, e.type, e.matchMode, e.record])) return e.source;
    return e.type === 'forward' ? `${e.domain}@${e.server}` : `${e.domain}${e.matchMode === 'exact' ? '@@@' : '@@'}${e.record || ''}`;
  };
  const old = new Set(parsed.entries.map((e) => e.id));
  const byLine = new Map(entries.filter((e) => e.source !== undefined).map((e) => [e.id, e]));
  const lines = original.split('\n').flatMap((line, i) => old.has(i) ? byLine.has(i) ? [render(byLine.get(i)!)] : [] : [line]);
  const added = entries.filter((e) => e.source === undefined).map(render);
  if (added.length && lines.at(-1) === '') lines.pop();
  return [...lines, ...added].join('\n');
}
