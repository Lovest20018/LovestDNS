import type { InputHTMLAttributes, ReactNode } from 'react';

type Props = Omit<InputHTMLAttributes<HTMLInputElement>, 'type' | 'role' | 'children'> & {
  label: ReactNode; variant?: 'switch' | 'checkbox';
};

export function Switch({ label, variant = 'switch', className = '', ...input }: Props) {
  return <label className={`ui-${variant} ${className}`}>
    <input {...input} type="checkbox" role={variant === 'switch' ? 'switch' : undefined} />{label}
  </label>;
}

export function Checkbox(props: Omit<Props, 'variant'>) {
  return <Switch {...props} variant="checkbox" />;
}
