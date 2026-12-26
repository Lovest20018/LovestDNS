import type { ReactNode } from 'react';

export function KeyValueGrid({ items, compact = false }: {
  items: readonly { label: string; value: ReactNode }[]; compact?: boolean;
}) {
  return <dl className={`ui-kv-grid${compact ? ' is-compact' : ''}`}>
    {items.map(item => <div key={item.label}><dt>{item.label}</dt><dd>{item.value}</dd></div>)}
  </dl>;
}
