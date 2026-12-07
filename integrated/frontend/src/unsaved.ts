import { useEffect } from 'react';
import { gatewayDrafts } from './gatewayDrafts.ts';
import { dirtyFileDrafts } from './fileDrafts.ts';

const drafts = new Set<symbol>();
let listeners = 0;
export function hasUnsavedChanges() { return gatewayDrafts.size > 0 || dirtyFileDrafts() || drafts.size > 0; }
export function confirmDiscard() { return !hasUnsavedChanges() || window.confirm('有未保存的配置，退出会清除内存中的草稿。确定继续？'); }
function beforeUnload(event: BeforeUnloadEvent) {
  if (hasUnsavedChanges()) { event.preventDefault(); event.returnValue = ''; }
}
export function useUnsavedChanges(dirty: boolean) {
  useEffect(() => {
    const id = Symbol();
    if (dirty) drafts.add(id);
    if (++listeners === 1) window.addEventListener('beforeunload', beforeUnload);
    return () => {
      drafts.delete(id);
      if (--listeners === 0) window.removeEventListener('beforeunload', beforeUnload);
    };
  }, [dirty]);
}
