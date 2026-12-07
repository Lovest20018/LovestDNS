import type { ReactNode } from 'react';

export function MetricCard({ label, value, detail, icon }: {
  label: string; value: ReactNode; detail?: ReactNode; icon?: ReactNode;
}) {
  return <div className="card suite-stat"><div><span>{label}</span>{icon}</div>
    <strong>{value}</strong>{detail && <small>{detail}</small>}
  </div>;
}
