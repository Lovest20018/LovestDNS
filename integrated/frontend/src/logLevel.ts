export type LogLevel = 'error' | 'warn' | 'info';

const EXPLICIT_LEVEL = /(?:(?:^|[\s\t\]])\[(FATAL|PANIC|CRITICAL|CRIT|ERROR|ERR|WARN|WARNING|INFO|DEBUG|TRACE)\]|(?:^|[\s\t])(?:level|lvl|severity)\s*=\s*"?(fatal|panic|critical|crit|error|err|warn|warning|info|debug|trace)"?(?:[\s\t]|$)|(?:^|[\s\t])(FATAL|PANIC|CRITICAL|CRIT|ERROR|WARN|WARNING|INFO|DEBUG|TRACE):(?:[\s\t]|$))/i;

export function classifyLogLevel(line: string): LogLevel {
  const explicit = EXPLICIT_LEVEL.exec(line);
  const tag = (explicit?.[1] ?? explicit?.[2] ?? explicit?.[3] ?? '').toLowerCase();
  if (tag) {
    if (['fatal', 'panic', 'critical', 'crit', 'error', 'err'].includes(tag)) return 'error';
    if (['warn', 'warning'].includes(tag)) return 'warn';
    return 'info';
  }
  if (/\b(fatal|panic|critical|crit|error|err)\b/i.test(line)) return 'error';
  if (/\b(warn|warning)\b/i.test(line)) return 'warn';
  return 'info';
}
