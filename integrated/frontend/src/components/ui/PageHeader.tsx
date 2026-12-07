import type { ReactNode, Ref } from 'react';

interface Props {
  title: string;
  headingRef?: Ref<HTMLHeadingElement>;
  subtitle?: ReactNode;
  actions?: ReactNode;
  badge?: ReactNode;
}

export function PageHeader({ title, headingRef, subtitle, actions, badge }: Props) {
  return <header className="suite-page-heading">
    <div><h1 ref={headingRef} tabIndex={-1}>{title}</h1>{badge}{subtitle && <p>{subtitle}</p>}</div>
    {actions}
  </header>;
}
