import type { RuntimeSnapshot } from './suiteApi.ts';
import type { QueryBucket, QuerySummary } from './queryRecords.ts';

export const RULE_UPDATE_PHASES: Record<NonNullable<RuntimeSnapshot['rule_update']>['phase'], string> = {
  running: '正在更新',
  succeeded: '已完成',
  failed: '更新失败',
  interrupted: '上次更新中断',
};

export const RULE_UPDATE_STEPS: Record<NonNullable<NonNullable<RuntimeSnapshot['rule_update']>['failed_step']>, string> = {
  recovery: '恢复旧规则',
  download: '下载或校验',
  ready: '等待核心就绪',
  apply: '应用与健康检查',
  record: '写入更新记录',
};

const defaultFormatTime = (value?: number) =>
  value ? new Date(value * 1000).toLocaleString('zh-CN', { hour12: false }) : '未采集';

export interface RuleUpdateLink {
  label: string;
  href: string;
}

export interface RuleUpdateAlertInfo {
  tone: 'error' | 'warning';
  recoveryPending: boolean;
  restartBlocked: boolean;
  title: string;
  detail: string;
  restartNote: string;
  historicalNote: string;
  links: RuleUpdateLink[];
}

export function ruleUpdateSummary(
  update: RuntimeSnapshot['rule_update'] | undefined,
  options: {
    historical: boolean;
    sampledAt?: number;
    formatTime?: (seconds?: number) => string;
  },
): RuleUpdateAlertInfo | null {
  if (!update) return null;
  const format = options.formatTime ?? defaultFormatTime;
  const historicalNote = options.historical && options.sampledAt
    ? `旧快照采样于 ${format(options.sampledAt)}`
    : '';
  const links: RuleUpdateLink[] = [{ label: '查看运行状态', href: '#/system?tab=status' }];
  links.push({ label: '查看更新日志', href: '#/system?tab=logs&component=updater' });

  if (update.recovery_pending) {
    links.push({ label: '主机维护命令', href: '#/settings?tab=service&section=commands' });
    const recoveryFailed = update.failed_step === 'recovery';
    const title = recoveryFailed
      ? '规则恢复失败 · 存在待恢复事务'
      : update.phase === 'failed'
        ? '规则更新失败 · 存在待恢复事务'
        : update.phase === 'interrupted'
          ? '规则更新中断 · 存在待恢复事务'
          : '规则更新待恢复';
    const detail = recoveryFailed
      ? '在线恢复旧规则未完成，请核对更新日志或主机维护命令。'
      : update.failed_step
        ? `阶段：${RULE_UPDATE_STEPS[update.failed_step]}，下次更新将先恢复旧规则。`
        : '上次规则替换未完成，下次更新将先恢复旧规则。';
    return {
      tone: recoveryFailed || update.phase === 'failed' ? 'error' : 'warning',
      recoveryPending: true,
      restartBlocked: true,
      title,
      detail,
      restartNote: '存在未完成规则事务，已暂缓重启 DNS 核心以保留恢复备份。',
      historicalNote,
      links,
    };
  }

  if (update.phase === 'failed' || update.phase === 'interrupted') {
    const title = `${RULE_UPDATE_PHASES[update.phase]}${update.failed_step ? ` · ${RULE_UPDATE_STEPS[update.failed_step]}` : ''}`;
    const parts: string[] = [];
    if (update.last_success_at) parts.push(`最近成功 ${format(update.last_success_at)}`);
    if (update.next_attempt_at) parts.push(`计划重试 ${format(update.next_attempt_at)}`);
    return {
      tone: 'warning',
      recoveryPending: false,
      restartBlocked: false,
      title,
      detail: parts.length ? `${parts.join(' · ')}。` : '请核对运行状态与更新日志。',
      restartNote: '',
      historicalNote,
      links,
    };
  }

  return null;
}

export interface RuntimeOverviewInfo {
  mode: 'loading' | 'live' | 'retained' | 'paused' | 'error';
  healthy: boolean;
  historical: boolean;
  title: string;
  subtitle: string;
  badge: { tone: 'good' | 'warning' | 'error' | 'neutral'; label: string };
}

export function runtimeOverviewState(input: {
  loading: boolean;
  runtime: RuntimeSnapshot | null;
  paused: boolean;
  runtimeStale: boolean;
  error: string;
  runtimeError: string;
  formatTime?: (seconds?: number) => string;
}): RuntimeOverviewInfo {
  const format = input.formatTime ?? defaultFormatTime;
  const { loading, runtime, paused, runtimeStale, error, runtimeError } = input;
  if (!runtime) {
    if (error) {
      return {
        mode: 'error',
        healthy: false,
        historical: false,
        title: '面板连接中断',
        subtitle: '尚未取得可用运行快照',
        badge: { tone: 'error', label: '连接中断' },
      };
    }
    if (runtimeError) {
      return {
        mode: 'error',
        healthy: false,
        historical: false,
        title: '运行状态暂不可用',
        subtitle: '尚未取得可用运行快照',
        badge: { tone: 'warning', label: '读取失败' },
      };
    }
    return {
      mode: 'loading',
      healthy: false,
      historical: false,
      title: loading ? '正在读取运行状态' : '等待运行状态',
      subtitle: '首次采样中，请稍候',
      badge: { tone: 'neutral', label: '首次加载' },
    };
  }

  if (error || runtimeError || runtimeStale) {
    return {
      mode: 'retained',
      healthy: false,
      historical: true,
      title: error ? '连接中断 · 保留旧快照' : runtimeError ? '读取中断 · 保留旧快照' : '样本已过期 · 保留旧快照',
      subtitle: `旧快照采样于 ${format(runtime.sampled_at)}`,
      badge: { tone: 'warning', label: '旧快照' },
    };
  }

  if (paused) {
    return {
      mode: 'paused',
      healthy: false,
      historical: true,
      title: '显示历史快照',
      subtitle: `自动刷新已暂停 · 旧快照采样于 ${format(runtime.sampled_at)}`,
      badge: { tone: 'neutral', label: '已暂停' },
    };
  }

  const healthy = runtime.ready && runtime.core_healthy && !runtime.error;
  return {
    mode: 'live',
    healthy,
    historical: false,
    title: healthy ? 'DNS 进程运行中' : 'DNS 进程需检查',
    subtitle: `进程状态采样于 ${format(runtime.sampled_at)}`,
    badge: { tone: healthy ? 'good' : 'warning', label: healthy ? '实时运行' : '需检查' },
  };
}

export interface AnalyticsViewInfo {
  kind: 'loading' | 'error' | 'disabled' | 'empty' | 'ready';
  retained: boolean;
  sampledAtText: string;
  staleReason: string;
}

export function analyticsViewState(input: {
  result: QuerySummary | null;
  fixedWindow?: boolean;
  error: string;
  connectionError: string;
  paused: boolean;
  formatTime?: (seconds?: number) => string;
}): AnalyticsViewInfo {
  const format = input.formatTime ?? defaultFormatTime;
  const { result, error, connectionError, paused } = input;
  if (!result) {
    if (error || connectionError) {
      return { kind: 'error', retained: false, sampledAtText: '', staleReason: '' };
    }
    return { kind: 'loading', retained: false, sampledAtText: '', staleReason: '' };
  }
  const sampledAtText = format(result.status.sampled_at);
  const retained = Boolean(error || connectionError || paused || input.fixedWindow);
  const staleReason = error
    ? '统计刷新失败，以下保留旧快照'
    : connectionError
      ? '面板连接中断，以下保留旧快照'
      : paused
        ? '自动刷新已暂停，以下保留旧快照'
        : input.fixedWindow ? '已固定统计时段，刷新可查看最新记录' : '';
  if (!result.status.enabled && result.total === 0) {
    return { kind: 'disabled', retained, sampledAtText, staleReason };
  }
  if (result.status.enabled && result.total === 0) {
    return { kind: 'empty', retained, sampledAtText, staleReason };
  }
  return { kind: 'ready', retained, sampledAtText, staleReason };
}

export function blockedSignalSummary(summary: Pick<QuerySummary, 'total' | 'evaluated' | 'blocked'>): {
  value: string;
  rate: number | null;
  detail: string;
} {
  const evaluated = Math.max(0, summary.evaluated);
  const blocked = Math.max(0, summary.blocked);
  const unevaluated = Math.max(0, summary.total - evaluated);
  if (evaluated === 0) {
    return {
      value: '—',
      rate: null,
      detail: '尚无明确过滤判定样本（不凭应答码推断）',
    };
  }
  const rate = (100 * blocked) / evaluated;
  return {
    value: blocked.toLocaleString(),
    rate,
    detail: `占已判定 ${rate.toFixed(1)}% · ${evaluated.toLocaleString()} 条有过滤判定${unevaluated > 0 ? ` · ${unevaluated.toLocaleString()} 条无判定不计入` : ''}`,
  };
}

export function bucketInterceptionText(bucket: Pick<QueryBucket, 'count' | 'evaluated' | 'blocked'>): string {
  if (bucket.evaluated === undefined || bucket.blocked === undefined) return '';
  const { evaluated, blocked } = bucket;
  if (evaluated === 0) return bucket.count > 0 ? '尚无过滤判定' : '';
  return `已确认拦截 ${blocked.toLocaleString()} / ${evaluated.toLocaleString()}`;
}

export function bucketTooltipAlignment(index: number, count: number): 'start' | 'end' {
  if (count <= 1) return 'end';
  return index >= Math.floor(count / 2) ? 'start' : 'end';
}

export function canRetryMaintenanceTask(input: {
  action?: 'apply_custom_mod' | 'save_redis_snapshot' | 'restart_dns_core';
  lookupMissing: boolean;
  expired: boolean;
  hasActiveTask: boolean;
  connectionError: boolean;
  readError: boolean;
  unsaved: boolean;
  sending: boolean;
  ruleRecoveryPending: boolean;
}): boolean {
  if (!input.action || !input.lookupMissing || input.expired || input.hasActiveTask
    || input.connectionError || input.readError || input.sending) {
    return false;
  }
  if (input.action === 'restart_dns_core' && input.ruleRecoveryPending) {
    return false;
  }
  return input.action === 'save_redis_snapshot' || !input.unsaved;
}
