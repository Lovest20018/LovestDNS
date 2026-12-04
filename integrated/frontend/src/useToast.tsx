import { useCallback, useEffect, useRef, useState } from 'react';

export function useToast() {
  const [message, setMessage] = useState('');
  const timeout = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      clearTimeout(timeout.current);
    };
  }, []);
  const showToast = useCallback((value: string) => {
    if (!mounted.current) return;
    clearTimeout(timeout.current);
    setMessage(value);
    timeout.current = setTimeout(() => setMessage(''), 2000);
  }, []);
  const ToastComponent = <div role="status" aria-live="polite" aria-atomic="true">
    {message && <div className="toast toast-success">{message}</div>}
  </div>;
  return { showToast, ToastComponent };
}
