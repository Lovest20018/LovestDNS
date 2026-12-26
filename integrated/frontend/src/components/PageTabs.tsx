import { useLayoutEffect, useRef, type ReactNode } from 'react';

export default function PageTabs({ label, className = '', children }: { label: string; className?: string; children: ReactNode }) {
  const ref = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    const nav = ref.current;
    if (!nav) return;
    function reveal() {
      const active = nav?.querySelector('[aria-current="page"], [aria-pressed="true"]');
      if (!nav || !active) return;
      const bounds = nav.getBoundingClientRect();
      const item = active.getBoundingClientRect();
      if (item.left < bounds.left) nav.scrollLeft += item.left - bounds.left;
      else if (item.right > bounds.right) nav.scrollLeft += item.right - bounds.right;
    }
    reveal();
    const resize = new ResizeObserver(reveal);
    resize.observe(nav);
    return () => resize.disconnect();
  }, [children]);
  return <nav className={`suite-page-tabs ${className}`} aria-label={label} ref={ref}>{children}</nav>;
}
