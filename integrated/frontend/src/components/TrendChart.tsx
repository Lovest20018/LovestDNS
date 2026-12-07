import { useId, useState } from 'react';
import type { TrendSample } from '../trend';
import { trendSegments } from '../trend';

const stamp = (at: number) => new Date(at * 1000).toLocaleTimeString('zh-CN', { hour12: false });

export default function TrendChart({ samples, field, label, unit, color = 'var(--accent-blue)', emptyLabel = '等待有效采样' }: {
  samples: TrendSample[]; field: Exclude<keyof TrendSample, 'at'>; label: string; unit: string; color?: string; emptyLabel?: string;
}) {
  const id = useId();
  const [selected, setSelected] = useState<number | null>(null);
  const segments = trendSegments(samples, field);
  const points = segments.flat();
  const latest = points.at(-1);
  const current = points.find(point => point.at === selected);
  const ratio = field.endsWith('Hit');
  const max = ratio ? 1 : Math.max(1, ...points.map(point => point[field]!)) * 1.15;
  const start = samples[0]?.at ?? 0;
  const lastTime = samples.at(-1)?.at ?? start;
  const x = (at: number) => 48 + (at - start) / Math.max(Number.EPSILON, lastTime - start) * 330;
  const y = (value: number) => 150 - value / max * 122;
  const format = (value: number) => ratio ? (value * 100).toLocaleString('zh-CN', { maximumFractionDigits: 2 }) + '%'
    : (field === 'memory' ? value / 1048576 : value).toLocaleString('zh-CN', { maximumFractionDigits: 3 });

  const describe = (point: TrendSample) => {
    const value = point[field]!;
    const reading = ratio ? `${Number((value * 100).toPrecision(15))}%` : field === 'memory' ? value / 1048576 : value;
    return `${new Date(point.at * 1000).toLocaleString('zh-CN')} · ${reading} ${unit}`;
  };

  return <div className="suite-chart">
    <div className="suite-chart-caption"><strong>{label}</strong><span><b>{latest ? format(latest[field]!) : '—'}</b> {unit}</span></div>
    <svg viewBox="0 0 390 192" role={latest ? 'slider' : 'img'} aria-label={label} tabIndex={latest ? 0 : undefined}
      aria-valuemin={latest ? 1 : undefined} aria-valuemax={points.length || undefined}
      aria-valuenow={latest ? points.indexOf(current ?? latest) + 1 : undefined}
      aria-valuetext={latest ? describe(current ?? latest) : undefined}
      onFocus={() => setSelected(latest?.at ?? null)} onBlur={() => setSelected(null)}
      onPointerLeave={() => setSelected(null)} onKeyDown={event => {
        if (!latest) return;
        const index = points.indexOf(current ?? latest);
        const next = { ArrowLeft: Math.max(index - 1, 0), ArrowRight: Math.min(index + 1, points.length - 1), Home: 0, End: points.length - 1 }[event.key];
        if (next !== undefined) { event.preventDefault(); setSelected(points[next].at); }
        if (event.key === 'Escape') setSelected(null);
      }}>
      <defs><linearGradient id={id} x1="0" y1="0" x2="0" y2="1" gradientUnits="objectBoundingBox">
        <stop offset="0%" stopColor={color} stopOpacity=".22" /><stop offset="100%" stopColor={color} stopOpacity=".02" />
      </linearGradient></defs>
      {[0, .5, 1].map(step => <g key={step}><line x1="48" x2="378" y1={y(step * max)} y2={y(step * max)} className="suite-chart-grid" />
        <text x="40" y={y(step * max) + 4} textAnchor="end">{format(step * max)}</text></g>)}
      {segments.map(part => {
        const coords = part.map(p => `${x(p.at)},${y(p[field]!)}`).join(' ');
        return <g key={part[0].at}>
          {part.length > 1 && <polygon points={`${x(part[0].at)},150 ${coords} ${x(part[part.length - 1].at)},150`} fill={`url(#${id})`} />}
          <polyline points={coords} fill="none" stroke={color} strokeWidth="2" strokeLinejoin="round" />
          {part.map(point => <g key={point.at} onPointerEnter={() => setSelected(point.at)} onClick={() => setSelected(point.at)}>
            <circle cx={x(point.at)} cy={y(point[field]!)} r={selected === point.at ? 4 : 2} fill={color} />
            <circle cx={x(point.at)} cy={y(point[field]!)} r="8" fill="transparent" />
          </g>)}
        </g>;
      })}
      {!latest && <text x="213" y="90" textAnchor="middle" className="suite-chart-placeholder">{emptyLabel}</text>}
      {!!samples.length && <text x="48" y="180">{stamp(start)}</text>}
      {lastTime > start && <text x="378" y="180" textAnchor="end">{stamp(lastTime)}</text>}
    </svg>
    {current && <output className="trend-readout">{describe(current)}</output>}
  </div>;
}
