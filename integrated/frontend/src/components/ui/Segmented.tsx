import type { ReactNode } from 'react';

export interface Segment<T extends string> { value: T; label: ReactNode; title?: string; href?: string }

export function Segmented<T extends string>({ label, options, value, onChange }: {
  label: string; options: readonly Segment<T>[]; value: T; onChange?: (value: T) => void;
}) {
  return <div className="ui-segmented" role="group" aria-label={label}>
    {options.map(option => option.href
      ? <a key={option.value} href={option.href} title={option.title} aria-current={value === option.value ? 'page' : undefined}>{option.label}</a>
      : <button key={option.value} type="button" title={option.title} aria-pressed={option.value === value}
          onClick={() => onChange?.(option.value)}>{option.label}</button>)}
  </div>;
}
