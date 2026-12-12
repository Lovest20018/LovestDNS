export interface GatewayDraft { url: string; token: string; revision: string }
export const gatewayDrafts = new Map<string, GatewayDraft>();

export function reconcileGatewayDraft(draft: GatewayDraft | undefined, config: { revision: string; url?: string }) {
  const dirty = !!draft && (!!draft.token || draft.url !== (config.url ?? ''));
  return { dirty, conflict: dirty && draft.revision !== config.revision };
}
