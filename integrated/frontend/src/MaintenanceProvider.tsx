import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { ApiError, errorText, suiteFetch } from './suiteApi';
import type { MaintenanceTask } from './suiteApi';
import { clearMaintenanceRequests, createMaintenanceRequest, pendingMaintenanceRequest, rememberMaintenanceRequest } from './maintenanceRequests';
import { isActiveTask, MaintenanceContext, requestExpired } from './maintenanceContext';
import type { Submission } from './maintenanceContext';
import { useSuiteConfig } from './suiteContext';
import { pollWhileVisible } from './visiblePolling';
import { reuseIfEqual } from './reuseIfEqual';

export default function MaintenanceProvider({ instance, allowed, children }: { instance?: string; allowed: boolean; children: ReactNode }) {
  const { paused } = useSuiteConfig();
  const [tasks, setTasks] = useState<MaintenanceTask[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [reading, setReading] = useState(false);
  const [readError, setReadError] = useState('');
  const [lookupMissing, setLookupMissing] = useState(false);
  const [submission, setSubmission] = useState<Submission | null>(() => {
    if (!allowed) return null;
    const pending = pendingMaintenanceRequest(instance);
    return pending && { action: pending.action, phase: 'uncertain' };
  });
  const latest = useRef<MaintenanceTask[]>([]);
  const inFlight = useRef<AbortController | null>(null);
  const sending = useRef<AbortController | null>(null);
  const pendingRestore = useRef(false);
  const generation = useRef(0);
  const receive = useCallback((items: MaintenanceTask[], accepted?: MaintenanceTask) => {
    const before = latest.current;
    const completed = items.some(task => !isActiveTask(task) && before.some(old => old.id === task.id && isActiveTask(old)));
    const next = reuseIfEqual(before, items);
    if (next !== before) {
      latest.current = next;
      setTasks(next);
    }
    if (completed || (accepted && !isActiveTask(accepted))) {
      window.dispatchEvent(new Event('lovestdns-config-changed'));
    }
  }, []);

  const read = useCallback(async (interactive: boolean) => {
    if (!allowed || inFlight.current || sending.current) return;
    const abort = new AbortController();
    inFlight.current = abort;
    if (interactive) setReading(true);
    const start = generation.current;
    try {
      const { tasks: rows } = await suiteFetch<{ tasks: MaintenanceTask[] }>('/api/maintenance/tasks', { signal: abort.signal, timeoutMs: 5000 });
      const pending = sending.current ? null : pendingMaintenanceRequest(instance);
      let recovered: MaintenanceTask | undefined;
      if (pending) {
        try {
          recovered = (await suiteFetch<{ task: MaintenanceTask }>(`/api/maintenance/tasks/${pending.request_id}`, { signal: abort.signal, timeoutMs: 5000 })).task;
        } catch (error) {
          if (!(error instanceof ApiError) || error.status !== 404) throw error;
        }
      }
      if (abort.signal.aborted || start !== generation.current) return;
      if (recovered) {
        clearMaintenanceRequests();
        setSubmission(null);
      } else if (pending?.retryRejected) {
        // The retry was rejected and a fresh lookup also found no accepted task.
        clearMaintenanceRequests();
        setSubmission(current => ({
          action: pending.action, phase: 'failed',
          detail: current?.detail ?? '原编号重试被拒绝，未查到受理记录。',
        }));
      }
      setLookupMissing(Boolean(pending && !recovered && !pending.retryRejected));
      receive(recovered ? [recovered, ...rows.filter(row => row.id !== recovered.id)] : rows, recovered);
      setLoaded(true);
      setReadError('');
    } catch (error) {
      if (!abort.signal.aborted && start === generation.current) {
        setReadError(errorText(error));
        setLookupMissing(false);
      }
    } finally {
      if (inFlight.current === abort) {
        inFlight.current = null;
        if (interactive) setReading(false);
      }
    }
  }, [allowed, instance, receive]);
  const refresh = useCallback(() => read(true), [read]);
  const shouldPoll = allowed && (!paused || submission?.phase === 'uncertain' || tasks.some(isActiveTask));
  useEffect(() => {
    if (!allowed) return;
    const onRestored = () => {
      if (inFlight.current) {
        inFlight.current.abort();
        inFlight.current = null;
        setReading(false);
      }
      if (sending.current) {
        pendingRestore.current = true;
        return;
      }
      void read(false);
    };
    window.addEventListener('lovestdns-auth-restored', onRestored);
    return () => window.removeEventListener('lovestdns-auth-restored', onRestored);
  }, [allowed, read]);

  useEffect(() => {
    if (!shouldPoll) return;
    const poll = () => read(false);
    const online = () => { if (!document.hidden) void poll(); };
    const stop = pollWhileVisible(document, poll,
      () => pendingMaintenanceRequest(instance) || latest.current.some(isActiveTask) ? 1800 : 7000);
    window.addEventListener('online', online);
    return () => { stop(); window.removeEventListener('online', online); };
  }, [instance, read, shouldPoll]);
  useEffect(() => {
    return () => {
      pendingRestore.current = false;
      inFlight.current?.abort();
      inFlight.current = null;
      sending.current?.abort();
    };
  }, [allowed, instance]);

  const submit = useCallback(async (action: MaintenanceTask['action'], expected: string | null = null) => {
    if (!instance || !allowed || sending.current || latest.current.some(isActiveTask)) return false;
    const prior = pendingMaintenanceRequest(instance);
    if (prior && (!lookupMissing || prior.retryRejected || requestExpired(prior) || prior.action !== action || prior.expected_sha256 !== expected)) return false;
    let request;
    try {
      request = prior ?? createMaintenanceRequest(action, expected);
    } catch (error) {
      setSubmission({ action, phase: 'failed', detail: `请求未发出。 ${errorText(error)}` });
      return false;
    }
    const body = { action, request_id: request.request_id, expected_sha256: expected };
    const abort = new AbortController();
    sending.current = abort;
    generation.current++;
    inFlight.current?.abort();
    inFlight.current = null;
    setReading(false);
    rememberMaintenanceRequest(instance, request);
    setLookupMissing(false);
    setSubmission({ action, phase: 'sending' });
    try {
      const { task } = await suiteFetch<{ task: MaintenanceTask }>('/api/maintenance/tasks', {
        method: 'POST', body: JSON.stringify(body), signal: abort.signal, timeoutMs: 6000,
      });
      if (abort.signal.aborted || pendingMaintenanceRequest(instance)?.request_id !== request.request_id) return false;
      clearMaintenanceRequests();
      setReadError('');
      setSubmission(null);
      receive([task, ...latest.current.filter(row => row.id !== task.id)].slice(0, 20), task);
      return true;
    } catch (error) {
      if (abort.signal.aborted || pendingMaintenanceRequest(instance)?.request_id !== request.request_id) return false;
      const rejected = error instanceof ApiError && [400, 403, 409, 412, 415].includes(error.status);
      if (rejected) {
        if (prior) rememberMaintenanceRequest(instance, { ...request, retryRejected: true });
        else clearMaintenanceRequests();
      }
      setSubmission({ action, phase: rejected && !prior ? 'failed' : 'uncertain', detail: errorText(error) });
      return false;
    } finally {
      sending.current = null;
      generation.current++;
      const shouldRead = !abort.signal.aborted;
      pendingRestore.current = false;
      if (shouldRead) void read(false);
    }
  }, [instance, allowed, lookupMissing, receive, read]);

  // Keep the original request for reconciliation when maintenance access returns.
  const pending = allowed ? pendingMaintenanceRequest(instance) : null;
  const dismissExpired = useCallback(() => {
    const pending = pendingMaintenanceRequest(instance);
    if (!pending || !lookupMissing || !requestExpired(pending)) return;
    clearMaintenanceRequests();
    setLookupMissing(false);
    setSubmission(null);
  }, [instance, lookupMissing]);
  const value = useMemo(() => ({ tasks, loaded, reading, readError, pending, lookupMissing, submission, refresh, submit, dismissExpired }),
    [tasks, loaded, reading, readError, pending, lookupMissing, submission, refresh, submit, dismissExpired]);
  return <MaintenanceContext.Provider value={value}>{children}</MaintenanceContext.Provider>;
}
