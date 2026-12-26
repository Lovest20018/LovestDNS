export function ProgressBar({ label, value, max = 100 }: { label: string; value: number; max?: number }) {
  const limit = Number.isFinite(max) && max > 0 ? max : 100;
  const current = Number.isFinite(value) ? Math.min(limit, Math.max(0, value)) : 0;
  return <div className="ui-progress" role="progressbar" aria-label={label} aria-valuemin={0} aria-valuemax={limit} aria-valuenow={current}>
    <span style={{ width: `${current / limit * 100}%` }} />
  </div>;
}
