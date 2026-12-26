import { maxBlockTtl } from './filterApi.ts';
import type { FilterSettings } from './filterApi.ts';

type Saved = FilterSettings & { revision: string };
export interface FilterDraft extends Saved {
  // Keep the last valid TTL while the user is editing an incomplete value.
  ttlInput: string;
}

export function filterDraft({ revision, enabled, local_rules, block_mode, block_ttl }: Saved): FilterDraft {
  return { revision, enabled, local_rules, block_mode, block_ttl, ttlInput: String(block_ttl) };
}

export function validTtlInput(text: string) {
  return /^\d+$/.test(text) && Number(text) <= maxBlockTtl;
}

export type FilterDraftEdit = Partial<Omit<FilterDraft, 'block_ttl'>>;

export function editFilterDraft(saved: Saved, current: FilterDraft, patch: FilterDraftEdit) {
  const next = { ...current, ...patch };
  if (validTtlInput(next.ttlInput)) next.block_ttl = Number(next.ttlInput);
  if (next.block_mode === 'refused') next.ttlInput = String(next.block_ttl);
  return next.revision === saved.revision && next.enabled === saved.enabled && next.local_rules === saved.local_rules
    && next.block_mode === saved.block_mode && validTtlInput(next.ttlInput) && next.block_ttl === saved.block_ttl
    ? null : next;
}
