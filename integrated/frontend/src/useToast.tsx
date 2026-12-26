import { useCallback } from 'react';
import { showToast as pushToast } from './feedback';
import type { ToastOptions, ToastTone } from './feedback';

export function useToast() {
  const showToast = useCallback((value: string, options: ToastOptions | ToastTone = 'success') => {
    pushToast(value, options);
  }, []);
  return { showToast, ToastComponent: null };
}
