type Visibility = Pick<Document, 'hidden' | 'addEventListener' | 'removeEventListener'>;

export function pollWhileVisible(visibility: Visibility, run: () => void | Promise<unknown>,
  delay: () => number | null, immediate = true) {
  let timer: ReturnType<typeof setTimeout> | undefined;
  let running = false;
  let disposed = false;
  const schedule = () => {
    if (disposed || visibility.hidden) return;
    const interval = delay();
    if (interval !== null) timer = setTimeout(() => void poll(), interval);
  };
  const poll = async () => {
    if (disposed || visibility.hidden || running) return;
    running = true;
    try {
      await run();
    } finally {
      running = false;
      schedule();
    }
  };
  const visibilityChanged = () => {
    clearTimeout(timer);
    if (!visibility.hidden) void poll();
  };
  visibility.addEventListener('visibilitychange', visibilityChanged);
  if (immediate) void poll();
  else schedule();
  return () => {
    disposed = true;
    clearTimeout(timer);
    visibility.removeEventListener('visibilitychange', visibilityChanged);
  };
}
