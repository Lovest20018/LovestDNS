import { Badge } from './ui';

export function ResponseBadge({ code, label }: { code?: string | null; label?: string }) {
  const tone = code === 'NOERROR' ? 'good' : code === 'REFUSED' || code === 'SERVFAIL' ? 'error'
    : ['FORMERR', 'NOTIMP', 'no_response_observed'].includes(code ?? '') ? 'warning' : 'neutral';
  return <Badge mono tone={tone}>{label ?? code ?? '未知'}</Badge>;
}
