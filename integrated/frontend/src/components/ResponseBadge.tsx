import { diagnosticResult, responseLabel } from '../dnsPresentation';
import type { SuiteDnsResult } from '../suiteApi';
import { Badge } from './ui';

export function ResponseBadge({ result }: { result: SuiteDnsResult }) {
  const { label, tone } = diagnosticResult(result);
  return <span title={result.rcode ? responseLabel(result.rcode) : undefined}><Badge tone={tone}>{label}</Badge></span>;
}
