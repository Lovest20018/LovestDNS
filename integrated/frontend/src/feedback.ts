// L2 floating feedback store shared across LovestDNS.
export type ToastTone = 'info' | 'success' | 'warn' | 'error';
export type ProgressTone = 'good' | 'warn' | 'error' | 'neutral';
export type PauseReason = 'hover' | 'focus';

export interface ToastOptions {
  tone?: ToastTone;
  duration?: number;
  key?: string;
}

export interface ToastItem {
  id: string;
  key: string;
  text: string;
  tone: ToastTone;
  count: number;
}

export interface ProgressTaskOptions {
  title?: string;
  total?: number;
  completed?: number;
  failed?: number;
  timedOut?: number;
  cancellable?: boolean;
  onStop?: () => void;
}

export interface ProgressTaskResult {
  title?: string;
  summary?: string;
  message?: string;
  tone?: ProgressTone;
  completed?: number;
  total?: number;
  failed?: number;
  timedOut?: number;
  duration?: number;
}

export interface ProgressTaskItem {
  id: string;
  title: string;
  total: number;
  completed: number;
  failed: number;
  timedOut: number;
  cancellable: boolean;
  stopping: boolean;
  phase: 'running' | 'done' | 'aborted';
  tone: ProgressTone;
  summary: string;
}

export interface FeedbackSnapshot {
  toasts: readonly ToastItem[];
  tasks: readonly ProgressTaskItem[];
}

interface ToastInternal extends ToastItem {
  duration: number;
  autoDismiss: boolean;
  remaining: number;
  startedAt: number;
  pausedReasons: Set<PauseReason>;
  timer: ReturnType<typeof setTimeout> | null;
}

interface TaskInternal extends ProgressTaskItem {
  onStop: (() => void) | null;
  autoDismiss: boolean;
  autoRemaining: number;
  autoStartedAt: number;
  pausedReasons: Set<PauseReason>;
  autoTimer: ReturnType<typeof setTimeout> | null;
}

const DEFAULT_TOAST_DURATION = 2800;
const RESULT_DURATION_SUCCESS = 2600;
const RESULT_DURATION_ISSUES = 5200;
const RESULT_DURATION_ABORTED = 4200;

let seq = 0;
const toasts = new Map<string, ToastInternal>();
const tasks = new Map<string, TaskInternal>();
const listeners = new Set<() => void>();
let snapshot: FeedbackSnapshot = { toasts: [], tasks: [] };

function durationOf(value: number | undefined, fallback: number): number {
  if (value === undefined) return fallback;
  const num = Number(value);
  if (Number.isNaN(num)) return fallback;
  if (!Number.isFinite(num)) return num > 0 ? Infinity : 0;
  return Math.max(0, num);
}

function countOf(value: number | undefined): number {
  const num = Number(value);
  return Number.isFinite(num) && num > 0 ? num : 0;
}

function emit() {
  snapshot = {
    toasts: [...toasts.values()].map(({ id, key, text, tone, count }) => ({ id, key, text, tone, count })),
    tasks: [...tasks.values()].map(({ id, title, total, completed, failed, timedOut, cancellable, stopping, phase, tone, summary }) => ({
      id, title, total, completed, failed, timedOut, cancellable, stopping, phase, tone, summary,
    })),
  };
  for (const listener of listeners) listener();
}

export function subscribeFeedback(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

export function getFeedbackSnapshot(): FeedbackSnapshot {
  return snapshot;
}

function armToastTimer(entry: ToastInternal) {
  if (entry.timer) clearTimeout(entry.timer);
  entry.timer = null;
  if (entry.pausedReasons.size > 0 || !(entry.remaining > 0) || !Number.isFinite(entry.remaining)) return;
  entry.startedAt = Date.now();
  entry.timer = setTimeout(() => dismissToast(entry.id), entry.remaining);
}

export function dismissToast(id: string) {
  for (const [key, entry] of toasts) {
    if (entry.id !== id) continue;
    if (entry.timer) clearTimeout(entry.timer);
    toasts.delete(key);
    emit();
    return;
  }
}

export function pauseToast(id: string, reason: PauseReason = 'hover') {
  for (const entry of toasts.values()) {
    if (entry.id !== id) continue;
    entry.pausedReasons.add(reason);
    if (!entry.timer) return;
    clearTimeout(entry.timer);
    entry.timer = null;
    entry.remaining = Math.max(0, entry.remaining - (Date.now() - entry.startedAt));
    return;
  }
}

export function resumeToast(id: string, reason: PauseReason = 'hover') {
  for (const entry of toasts.values()) {
    if (entry.id !== id) continue;
    entry.pausedReasons.delete(reason);
    if (entry.pausedReasons.size > 0 || entry.timer || !entry.autoDismiss) return;
    if (entry.remaining <= 0) { dismissToast(entry.id); return; }
    armToastTimer(entry);
    return;
  }
}

export function showToast(message: string, options: ToastOptions | ToastTone = {}) {
  const text = String(message ?? '').trim();
  if (!text) return null;
  const opts: ToastOptions = typeof options === 'string' ? { tone: options } : options;
  const tone: ToastTone = opts.tone && ['info', 'success', 'warn', 'error'].includes(opts.tone) ? opts.tone : 'info';
  const duration = durationOf(opts.duration, DEFAULT_TOAST_DURATION);
  const autoDismiss = duration > 0 && Number.isFinite(duration);
  const key = opts.key ?? `${tone}|${text}`;
  const existing = toasts.get(key);
  if (existing) {
    existing.text = text;
    existing.tone = tone;
    existing.duration = duration;
    existing.autoDismiss = autoDismiss;
    existing.remaining = duration;
    existing.count += 1;
    armToastTimer(existing);
    emit();
    return existing.id;
  }
  const id = `toast-${++seq}`;
  const entry: ToastInternal = {
    id, key, text, tone, count: 1, duration, autoDismiss, remaining: duration, startedAt: 0, pausedReasons: new Set(), timer: null,
  };
  toasts.set(key, entry);
  armToastTimer(entry);
  emit();
  return id;
}

export const toast = Object.assign(
  (message: string, options?: ToastOptions | ToastTone) => showToast(message, options),
  {
    info: (message: string, options: ToastOptions = {}) => showToast(message, { ...options, tone: 'info' }),
    success: (message: string, options: ToastOptions = {}) => showToast(message, { ...options, tone: 'success' }),
    warn: (message: string, options: ToastOptions = {}) => showToast(message, { ...options, tone: 'warn' }),
    error: (message: string, options: ToastOptions = {}) => showToast(message, { ...options, tone: 'error' }),
  },
);

function armTaskTimer(entry: TaskInternal) {
  if (entry.autoTimer) clearTimeout(entry.autoTimer);
  entry.autoTimer = null;
  if (entry.pausedReasons.size > 0 || !(entry.autoRemaining > 0) || !Number.isFinite(entry.autoRemaining)) return;
  entry.autoStartedAt = Date.now();
  entry.autoTimer = setTimeout(() => dismissProgressTask(entry.id), entry.autoRemaining);
}

export function dismissProgressTask(id: string) {
  const entry = tasks.get(id);
  if (!entry) return;
  if (entry.autoTimer) clearTimeout(entry.autoTimer);
  tasks.delete(id);
  emit();
}

export function pauseProgressTask(id: string, reason: PauseReason = 'hover') {
  const entry = tasks.get(id);
  if (!entry) return;
  entry.pausedReasons.add(reason);
  if (!entry.autoTimer) return;
  clearTimeout(entry.autoTimer);
  entry.autoTimer = null;
  entry.autoRemaining = Math.max(0, entry.autoRemaining - (Date.now() - entry.autoStartedAt));
}

export function resumeProgressTask(id: string, reason: PauseReason = 'hover') {
  const entry = tasks.get(id);
  if (!entry) return;
  entry.pausedReasons.delete(reason);
  if (entry.pausedReasons.size > 0 || entry.autoTimer || !entry.autoDismiss) return;
  if (entry.autoRemaining <= 0) { dismissProgressTask(entry.id); return; }
  armTaskTimer(entry);
}

export function stopProgressTask(id: string) {
  const entry = tasks.get(id);
  if (!entry || !entry.cancellable || entry.phase !== 'running' || entry.stopping) return;
  entry.stopping = true;
  emit();
  try {
    if (entry.onStop) entry.onStop();
    else finishProgressTask(id, 'aborted', { summary: '已停止' });
  } catch {
    finishProgressTask(id, 'aborted', { summary: '已停止' });
  }
}

function finishProgressTask(id: string, kind: 'done' | 'aborted', resultInput: ProgressTaskResult | string = {}) {
  const entry = tasks.get(id);
  if (!entry || entry.phase !== 'running') return;
  const result: ProgressTaskResult = typeof resultInput === 'string' ? { summary: resultInput } : resultInput;
  if (result.title !== undefined) entry.title = String(result.title);
  if (result.total !== undefined) entry.total = countOf(result.total);
  if (result.completed !== undefined) entry.completed = countOf(result.completed);
  if (result.failed !== undefined) entry.failed = countOf(result.failed);
  if (result.timedOut !== undefined) entry.timedOut = countOf(result.timedOut);
  entry.phase = kind;
  const hasIssues = entry.failed > 0 || entry.timedOut > 0;
  const fallbackTone: ProgressTone = kind === 'aborted' ? 'warn' : entry.failed > 0 ? 'error' : entry.timedOut > 0 ? 'warn' : 'good';
  entry.tone = result.tone ?? fallbackTone;
  const custom = result.summary ?? result.message;
  if (custom && String(custom).trim()) {
    entry.summary = String(custom);
  } else {
    const parts = [kind === 'aborted' ? '已停止' : '已完成'];
    if (entry.total > 0) parts.push(`${entry.completed}/${entry.total}`);
    if (entry.failed > 0) parts.push(`失败 ${entry.failed}`);
    if (entry.timedOut > 0) parts.push(`超时 ${entry.timedOut}`);
    entry.summary = parts.join(' · ');
  }
  const fallbackDuration = kind === 'aborted' ? RESULT_DURATION_ABORTED : hasIssues ? RESULT_DURATION_ISSUES : RESULT_DURATION_SUCCESS;
  const duration = durationOf(result.duration, fallbackDuration);
  entry.autoDismiss = duration > 0 && Number.isFinite(duration);
  entry.autoRemaining = entry.autoDismiss ? duration : 0;
  armTaskTimer(entry);
  emit();
}

export function createProgressTask(options: ProgressTaskOptions = {}) {
  const id = `task-${++seq}`;
  const entry: TaskInternal = {
    id,
    title: options.title ?? '处理中',
    total: countOf(options.total),
    completed: countOf(options.completed),
    failed: countOf(options.failed),
    timedOut: countOf(options.timedOut),
    cancellable: options.cancellable ?? Boolean(options.onStop),
    stopping: false,
    phase: 'running',
    tone: 'neutral',
    summary: '',
    onStop: options.onStop ?? null,
    autoDismiss: false,
    autoRemaining: 0,
    autoStartedAt: 0,
    pausedReasons: new Set(),
    autoTimer: null,
  };
  tasks.set(id, entry);
  emit();
  return {
    id,
    update(patch: Partial<ProgressTaskOptions>) {
      const current = tasks.get(id);
      if (!current || current.phase !== 'running') return;
      if (patch.title !== undefined) current.title = String(patch.title);
      if (patch.total !== undefined) current.total = countOf(patch.total);
      if (patch.completed !== undefined) current.completed = countOf(patch.completed);
      if (patch.failed !== undefined) current.failed = countOf(patch.failed);
      if (patch.timedOut !== undefined) current.timedOut = countOf(patch.timedOut);
      if (patch.cancellable !== undefined) current.cancellable = Boolean(patch.cancellable);
      if (patch.onStop !== undefined) current.onStop = patch.onStop ?? null;
      emit();
    },
    complete: (result?: ProgressTaskResult | string) => finishProgressTask(id, 'done', result),
    abort: (result?: ProgressTaskResult | string) => finishProgressTask(id, 'aborted', result),
    dismiss: () => dismissProgressTask(id),
  };
}

export function resetFeedback() {
  for (const entry of toasts.values()) if (entry.timer) clearTimeout(entry.timer);
  for (const entry of tasks.values()) if (entry.autoTimer) clearTimeout(entry.autoTimer);
  toasts.clear();
  tasks.clear();
  emit();
}
