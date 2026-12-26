import { Children, Fragment } from 'react';
import type { ReactNode } from 'react';
import { Badge, MetricCard } from './ui';
import { AlertCircle, Database, Radio, Server } from 'lucide-react';
import type { LucideIcon } from 'lucide-react';

const LONG_REQ_ID = /^(.*?) · 请求 ([a-f0-9]{16,})(.*)$/i;
function formatNoticeChildren(children: ReactNode): ReactNode {
  return Children.map(children, (child, index) => {
    if (typeof child !== 'string') return child;
    const match = LONG_REQ_ID.exec(child);
    if (!match) return child;
    const [, before, id, after] = match;
    return <Fragment key={index}>{before}<code className="suite-notice-req" title={`请求 ${id}`}>#{id.slice(0, 8)}</code>{after}</Fragment>;
  });
}

export function Empty({ title, children, icon: Icon = Database }: { title: string; children?: ReactNode; icon?: LucideIcon }) {
  return <div className="suite-empty"><span className="suite-empty-icon"><Icon size={23} /></span><strong>{title}</strong>{children && <p>{children}</p>}</div>;
}
export function Notice({ children, tone = 'info' }: { children: ReactNode; tone?: 'info' | 'warning' | 'error' }) {
  return <div className={`suite-notice is-${tone}`} role={tone === 'error' ? 'alert' : 'status'}><AlertCircle size={16} /><div>{formatNoticeChildren(children)}</div></div>;
}
export function Status({ value, label }: { value: 'good' | 'warning' | 'error' | 'neutral'; label: string }) {
  return <Badge className="suite-status" tone={value}>{label}</Badge>;
}
export function Section({ title, subtitle, icon: Icon, actions, children }: { title: string; subtitle?: string; icon?: LucideIcon; actions?: ReactNode; children: ReactNode }) {
  return <section className="card suite-section"><header><div>{Icon && <Icon size={18} />}<div><h2>{title}</h2>{subtitle && <p>{subtitle}</p>}</div></div>{actions}</header>{children}</section>;
}
export function Stat({ label, value, detail, icon: Icon = Server }: { label: string; value: ReactNode; detail: string; icon?: LucideIcon }) {
  return <MetricCard label={label} value={value} detail={detail} icon={<Icon size={18} />} />;
}
export function Offline() { return <Empty icon={Radio} title="等待 DNS 服务响应">请检查服务状态，或稍后点击刷新重试。</Empty>; }
