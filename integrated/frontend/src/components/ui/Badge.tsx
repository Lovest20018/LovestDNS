import type { ReactNode } from 'react';

export type BadgeTone = 'neutral' | 'good' | 'warning' | 'error' | 'info' | 'accent';

export function Badge({ children, tone = 'neutral', mono, className = '' }: {
  children: ReactNode; tone?: BadgeTone; mono?: boolean; className?: string;
}) {
  return <span className={`ui-badge is-${tone} ${className}${mono ? ' is-mono' : ''}`}>
    <i aria-hidden="true" />{children}
  </span>;
}
