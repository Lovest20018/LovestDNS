import { useCallback, useEffect, useMemo, useState } from 'react';
import { readObservations, sourceAddressKey } from './sourceDevices';
import type { Observations, SourceDevice } from './sourceDevices';
import { errorText } from './suiteApi';

export function useSourceObservations(instance: string, dependency?: string, catalog?: readonly SourceDevice[]) {
  const [result, setResult] = useState<Observations>();
  const [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);
  const reload = useCallback(() => setRefresh(value => value + 1), []);
  const value = result?.instance_id === instance ? result : undefined;
  useEffect(() => {
    if (!instance) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      if (!document.hidden) {
        try {
          const next = await readObservations(instance, { signal: controller.signal });
          if (!controller.signal.aborted) { setResult(next); setError(''); }
        } catch (reason) {
          if (!controller.signal.aborted) { setError(errorText(reason)); setResult(undefined); }
        }
      }
      if (!controller.signal.aborted) timer = setTimeout(poll, 30000);
    };
    void poll();
    window.addEventListener('lovestdns-auth-restored', reload);
    return () => {
      window.removeEventListener('lovestdns-auth-restored', reload);
      controller.abort(); clearTimeout(timer);
    };
  }, [instance, refresh, reload, dependency, catalog]);
  const byIp = useMemo(() => new Map(value?.items.map(item => [sourceAddressKey(item.ip), item])), [value]);
  return { value, byIp, reload, error };
}
