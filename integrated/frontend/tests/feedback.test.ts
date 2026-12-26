import test from 'node:test';
import assert from 'node:assert/strict';
import {
  createProgressTask, dismissToast, getFeedbackSnapshot, pauseProgressTask, pauseToast,
  resetFeedback, resumeProgressTask, resumeToast, showToast, stopProgressTask, toast,
} from '../src/feedback.ts';
import { classifyLogLevel } from '../src/logLevel.ts';

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

test('toast stacks distinct messages, deduplicates identical ones with counter, and supports dismiss', () => {
  resetFeedback();
  const first = showToast('已复制日志', { tone: 'success', duration: 0 });
  const dup = showToast('已复制日志', { tone: 'success', duration: 0 });
  const err = toast.error('请求失败', { duration: 0 });
  assert.equal(first, dup);
  const snap = getFeedbackSnapshot();
  assert.equal(snap.toasts.length, 2);
  assert.equal(snap.toasts[0].count, 2);
  assert.equal(snap.toasts[1].tone, 'error');
  dismissToast(err!);
  assert.equal(getFeedbackSnapshot().toasts.length, 1);
  resetFeedback();
});

test('toast auto-dismiss pauses independently on hover and focus and stays paused on dedupe', async () => {
  resetFeedback();
  const id = showToast('保存完成', { tone: 'success', duration: 40 })!;
  pauseToast(id, 'hover');
  pauseToast(id, 'focus');
  await wait(70);
  assert.equal(getFeedbackSnapshot().toasts.length, 1);

  // Deduplicating while paused must not arm the timer prematurely.
  showToast('保存完成', { tone: 'success', duration: 40 });
  assert.equal(getFeedbackSnapshot().toasts[0].count, 2);
  await wait(70);
  assert.equal(getFeedbackSnapshot().toasts.length, 1);

  // Releasing only hover while still focused keeps the toast paused.
  resumeToast(id, 'hover');
  await wait(70);
  assert.equal(getFeedbackSnapshot().toasts.length, 1);

  // Releasing focus resumes and auto-dismisses.
  resumeToast(id, 'focus');
  await wait(90);
  assert.equal(getFeedbackSnapshot().toasts.length, 0);
  resetFeedback();
});

test('progress task updates counts, supports stop callback, and completes with summary', () => {
  resetFeedback();
  let stopped = false;
  const task = createProgressTask({ title: '规则更新', total: 4, onStop: () => { stopped = true; task.abort({ completed: 2, total: 4, duration: 0 }); } });
  task.update({ completed: 2, failed: 1 });
  let snap = getFeedbackSnapshot();
  assert.equal(snap.tasks.length, 1);
  assert.equal(snap.tasks[0].completed, 2);
  assert.equal(snap.tasks[0].failed, 1);
  stopProgressTask(task.id);
  assert.equal(stopped, true);
  snap = getFeedbackSnapshot();
  assert.equal(snap.tasks[0].phase, 'aborted');
  assert.equal(snap.tasks[0].tone, 'warn');
  assert.match(snap.tasks[0].summary, /已停止/);
  task.dismiss();
  assert.equal(getFeedbackSnapshot().tasks.length, 0);
  resetFeedback();
});

test('progress task completion honors hover and focus pause before auto-dismissing', async () => {
  resetFeedback();
  const task = createProgressTask({ title: '缓存保存', total: 1 });
  pauseProgressTask(task.id, 'hover');
  pauseProgressTask(task.id, 'focus');
  task.complete({ completed: 1, total: 1, duration: 40 });
  await wait(70);
  assert.equal(getFeedbackSnapshot().tasks.length, 1);
  resumeProgressTask(task.id, 'hover');
  await wait(70);
  assert.equal(getFeedbackSnapshot().tasks.length, 1);
  resumeProgressTask(task.id, 'focus');
  await wait(90);
  assert.equal(getFeedbackSnapshot().tasks.length, 0);
  resetFeedback();
});

test('expired countdown dismisses immediately on final resume while permanent items stay', () => {
  resetFeedback();
  const realNow = Date.now;
  let now = 10000;
  Date.now = () => now;
  try {
    const timed = showToast('即将消失', { tone: 'info', duration: 50 })!;
    const sticky = showToast('常驻提示', { tone: 'warn', duration: 0 })!;
    now += 100; // Simulate delayed timer callback before hover pause fires.
    pauseToast(timed, 'hover');
    pauseToast(sticky, 'hover');
    assert.equal(getFeedbackSnapshot().toasts.length, 2);
    resumeToast(timed, 'hover');
    resumeToast(sticky, 'hover');
    assert.deepEqual(getFeedbackSnapshot().toasts.map(item => item.id), [sticky]);

    const task = createProgressTask({ title: '规则更新', total: 1 });
    task.complete({ completed: 1, total: 1, duration: 50 });
    now += 100;
    pauseProgressTask(task.id, 'hover');
    assert.equal(getFeedbackSnapshot().tasks.length, 1);
    resumeProgressTask(task.id, 'hover');
    assert.equal(getFeedbackSnapshot().tasks.length, 0);
  } finally {
    Date.now = realNow;
    resetFeedback();
  }
});

test('classifyLogLevel prioritizes explicit log tags over message keywords', () => {
  assert.equal(classifyLogLevel('2026-01-01 [INFO] error count: 0'), 'info');
  assert.equal(classifyLogLevel('[INFO][manager] error count: 0'), 'info');
  assert.equal(classifyLogLevel('[manager][INFO] error count: 0'), 'info');
  assert.equal(classifyLogLevel('[WARN]recovered from error'), 'warn');
  assert.equal(classifyLogLevel('2026-01-01 [WARN] recovered from error'), 'warn');
  assert.equal(classifyLogLevel('2026-01-01 [CRITICAL] service stopped'), 'error');
  assert.equal(classifyLogLevel('ts=1 level=info msg="error=0"'), 'info');
  assert.equal(classifyLogLevel('ERROR: upstream failed'), 'error');
  assert.equal(classifyLogLevel('WARN: high latency'), 'warn');
  assert.equal(classifyLogLevel('plain fallback error message'), 'error');
  assert.equal(classifyLogLevel('plain fallback warning message'), 'warn');
  assert.equal(classifyLogLevel('regular operational message'), 'info');
});
