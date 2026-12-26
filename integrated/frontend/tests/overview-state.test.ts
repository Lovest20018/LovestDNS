import assert from 'node:assert/strict';
import test from 'node:test';
import {
  analyticsViewState,
  blockedSignalSummary,
  bucketInterceptionText,
  bucketTooltipAlignment,
  canRetryMaintenanceTask,
  ruleUpdateSummary,
  runtimeOverviewState,
} from '../src/overviewState.ts';
import type { RuntimeSnapshot } from '../src/suiteApi.ts';
import type { QuerySummary } from '../src/queryRecords.ts';
import { recording } from './support.ts';

const fmt = (seconds?: number) => (seconds ? `T+${seconds}` : '未采集');

function runtimeSample(patch: Partial<RuntimeSnapshot> = {}): RuntimeSnapshot {
  return {
    schema_version: 1,
    sampled_at: 1700000123,
    ready: true,
    core_healthy: true,
    components: {},
    layers: {},
    ...patch,
  };
}

function summarySample(patch: Partial<QuerySummary> = {}): QuerySummary {
  return {
    instance_id: 'inst-1',
    status: { ...recording, sampled_at: 1700000456 },
    start: 1700000000,
    end: 1700003600,
    snapshot: 10,
    total: 20,
    source_count: 2,
    latency_samples: 20,
    latency_scopes: { mosdns_entry_processing: 20 },
    p95_ms: 4.5,
    buckets: [],
    domains: [],
    sources: [],
    evaluated: 10,
    blocked: 2,
    blocked_sources: [],
    ...patch,
  };
}

test('rule update recovery pending surfaces restart restriction, tone and role-aware links', () => {
  const interrupted = ruleUpdateSummary(
    { phase: 'interrupted', recovery_pending: true, failed_step: 'apply' },
    { historical: false, formatTime: fmt },
  );
  assert(interrupted);
  assert.equal(interrupted.tone, 'warning');
  assert.equal(interrupted.recoveryPending, true);
  assert.equal(interrupted.restartBlocked, true);
  assert.match(interrupted.restartNote, /暂缓重启 DNS 核心/);
  assert.deepEqual(interrupted.links.map((item) => item.href), [
    '#/system?tab=status',
    '#/system?tab=logs&component=updater',
    '#/settings?tab=service&section=commands',
  ]);

  const recoveryFailed = ruleUpdateSummary(
    { phase: 'failed', recovery_pending: true, failed_step: 'recovery' },
    { historical: true, sampledAt: 1700000200, formatTime: fmt },
  );
  assert(recoveryFailed);
  assert.equal(recoveryFailed.tone, 'error');
  assert.equal(recoveryFailed.restartBlocked, true);
  assert.match(recoveryFailed.title, /规则恢复失败/);
  assert.match(recoveryFailed.restartNote, /暂缓重启 DNS 核心/);
  assert.equal((recoveryFailed.detail + recoveryFailed.restartNote).match(/保留恢复/g)?.length, 1);
  assert.equal(recoveryFailed.historicalNote, '旧快照采样于 T+1700000200');
  assert.deepEqual(recoveryFailed.links.map((item) => item.href), [
    '#/system?tab=status',
    '#/system?tab=logs&component=updater',
    '#/settings?tab=service&section=commands',
  ]);

  const transientFailure = ruleUpdateSummary(
    { phase: 'failed', recovery_pending: false, failed_step: 'download', last_success_at: 100, next_attempt_at: 200 },
    { historical: false, formatTime: fmt },
  );
  assert(transientFailure);
  assert.equal(transientFailure.restartBlocked, false);
  assert.equal(transientFailure.restartNote, '');
  assert.match(transientFailure.detail, /T\+100/);
  assert.match(transientFailure.detail, /T\+200/);

  assert.equal(
    ruleUpdateSummary(
      { phase: 'succeeded', recovery_pending: false },
      { historical: false, formatTime: fmt },
    ),
    null,
  );
});

test('runtime overview separates first load, live, paused, and disconnected retained snapshots with sampling time', () => {
  const firstLoad = runtimeOverviewState({
    loading: true, runtime: null, paused: false, runtimeStale: false, error: '', runtimeError: '', formatTime: fmt,
  });
  assert.equal(firstLoad.mode, 'loading');
  assert.equal(firstLoad.historical, false);

  const live = runtimeOverviewState({
    loading: false, runtime: runtimeSample(), paused: false, runtimeStale: false, error: '', runtimeError: '', formatTime: fmt,
  });
  assert.equal(live.mode, 'live');
  assert.equal(live.healthy, true);
  assert.equal(live.title, 'DNS 进程运行中');
  assert.equal(live.subtitle, '进程状态采样于 T+1700000123');
  for (const runtime of [runtimeSample({ ready: false }), runtimeSample({ error: 'unavailable' })]) {
    const incomplete = runtimeOverviewState({ loading: false, runtime, paused: false, runtimeStale: false, error: '', runtimeError: '' });
    assert.equal(incomplete.healthy, false);
    assert.equal(incomplete.badge.tone, 'warning');
  }

  const retained = runtimeOverviewState({
    loading: false, runtime: runtimeSample(), paused: false, runtimeStale: true, error: '连接中断', runtimeError: '', formatTime: fmt,
  });
  assert.equal(retained.mode, 'retained');
  assert.equal(retained.healthy, false);
  assert.equal(retained.historical, true);
  assert.match(retained.title, /保留旧快照/);
  assert.equal(retained.subtitle, '旧快照采样于 T+1700000123');

  const paused = runtimeOverviewState({
    loading: false, runtime: runtimeSample(), paused: true, runtimeStale: false, error: '', runtimeError: '', formatTime: fmt,
  });
  assert.equal(paused.mode, 'paused');
  assert.equal(paused.historical, true);
  assert.match(paused.subtitle, /T\+1700000123/);

  const errorEmpty = runtimeOverviewState({
    loading: false, runtime: null, paused: false, runtimeStale: false, error: 'timeout', runtimeError: '', formatTime: fmt,
  });
  assert.equal(errorEmpty.mode, 'error');
  assert.equal(errorEmpty.historical, false);
});

test('analytics state separates loading, disabled, empty, error, and disconnected retained snapshots', () => {
  assert.equal(
    analyticsViewState({ result: null, error: '', connectionError: '', paused: false, formatTime: fmt }).kind,
    'loading',
  );
  assert.equal(
    analyticsViewState({ result: null, error: '503', connectionError: '', paused: false, formatTime: fmt }).kind,
    'error',
  );

  const disabled = analyticsViewState({
    result: summarySample({ status: { ...recording, enabled: false, active: false, phase: 'disabled' }, total: 0, evaluated: 0, blocked: 0 }),
    error: '', connectionError: '', paused: false, formatTime: fmt,
  });
  assert.equal(disabled.kind, 'disabled');

  const empty = analyticsViewState({
    result: summarySample({ total: 0, evaluated: 0, blocked: 0 }),
    error: '', connectionError: '', paused: false, formatTime: fmt,
  });
  assert.equal(empty.kind, 'empty');
  assert.equal(empty.sampledAtText, 'T+1700000456');

  const retained = analyticsViewState({
    result: summarySample(),
    error: 'network error', connectionError: '', paused: false, formatTime: fmt,
  });
  assert.equal(retained.kind, 'ready');
  assert.equal(retained.retained, true);
  assert.equal(retained.sampledAtText, 'T+1700000456');
  assert.match(retained.staleReason, /保留旧快照/);
});

test('a pinned or restored analytics window stays historical without a connection failure', () => {
  const view = analyticsViewState({ result: summarySample(), error: '', connectionError: '', paused: false, fixedWindow: true, formatTime: fmt });
  assert.equal(view.retained, true);
  assert.equal(view.kind, 'ready');
  assert.equal(view.sampledAtText, 'T+1700000456');
  assert.match(view.staleReason, /固定统计时段/);
});

test('blocked summary uses evaluated requests as denominator and avoids response code inference', () => {
  const unevaluatedOnly = blockedSignalSummary({ total: 50, evaluated: 0, blocked: 0 });
  assert.equal(unevaluatedOnly.value, '—');
  assert.equal(unevaluatedOnly.rate, null);
  assert.match(unevaluatedOnly.detail, /不凭应答码推断/);

  const partialEvaluated = blockedSignalSummary({ total: 100, evaluated: 40, blocked: 10 });
  assert.equal(partialEvaluated.value, '10');
  assert.equal(partialEvaluated.rate, 25);
  assert.match(partialEvaluated.detail, /25\.0%/);
  assert.match(partialEvaluated.detail, /60 条无判定不计入/);

  const fullyEvaluated = blockedSignalSummary({ total: 40, evaluated: 40, blocked: 0 });
  assert.equal(fullyEvaluated.value, '0');
  assert.equal(fullyEvaluated.rate, 0);
  assert.doesNotMatch(fullyEvaluated.detail, /无判定/);
});

test('trend tooltip flips to the opposite side and reports optional bucket interception counts', () => {
  assert.equal(bucketTooltipAlignment(0, 12), 'end');
  assert.equal(bucketTooltipAlignment(5, 12), 'end');
  assert.equal(bucketTooltipAlignment(6, 12), 'start');
  assert.equal(bucketTooltipAlignment(11, 12), 'start');
  assert.equal(bucketTooltipAlignment(23, 24), 'start');
  assert.equal(bucketTooltipAlignment(0, 1), 'end');
  assert.equal(bucketInterceptionText({ count: 10 }), '');
  assert.equal(bucketInterceptionText({ count: 10, evaluated: 4 }), '');
  assert.equal(bucketInterceptionText({ count: 10, blocked: 2 }), '');
  assert.equal(bucketInterceptionText({ count: 0, evaluated: 0, blocked: 0 }), '');
  assert.equal(bucketInterceptionText({ count: 5, evaluated: 0, blocked: 0 }), '尚无过滤判定');
  assert.equal(bucketInterceptionText({ count: 20, evaluated: 12, blocked: 4 }), '已确认拦截 4 / 12');
});

test('pending restart cannot be retried while rule recovery is pending', () => {
  const base = {
    action: 'restart_dns_core' as const,
    lookupMissing: true,
    expired: false,
    hasActiveTask: false,
    connectionError: false,
    readError: false,
    unsaved: false,
    sending: false,
    ruleRecoveryPending: true,
  };
  assert.equal(canRetryMaintenanceTask(base), false);
  assert.equal(canRetryMaintenanceTask({ ...base, ruleRecoveryPending: false }), true);
  assert.equal(canRetryMaintenanceTask({ ...base, action: 'save_redis_snapshot', unsaved: true }), true);
  assert.equal(canRetryMaintenanceTask({ ...base, action: 'apply_custom_mod' }), true);
  assert.equal(canRetryMaintenanceTask({ ...base, action: 'apply_custom_mod', unsaved: true }), false);
});
