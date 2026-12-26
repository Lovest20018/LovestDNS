import { useId, useLayoutEffect, useRef } from 'react';
import type { ReactNode } from 'react';

interface DialogProps {
  open: boolean;
  onClose: () => void;
  title: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  variant?: 'dialog' | 'drawer';
  className?: string;
}

function DialogSurface({ onClose, title, children, footer, variant = 'dialog', className = '' }: Omit<DialogProps, 'open'>) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();

  useLayoutEffect(() => {
    const node = ref.current;
    const trigger = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    if (node && !node.open) {
      node.showModal();
      node.scrollTop = 0;
    }
    return () => {
      if (node?.open) node.close();
      if (trigger?.isConnected) trigger.focus({ preventScroll: true });
    };
  }, []);

  const base = variant === 'drawer' ? 'ui-drawer' : 'ui-dialog';
  return <dialog ref={ref} className={`${base}${className ? ` ${className}` : ''}`} aria-labelledby={titleId}
    onCancel={event => { event.preventDefault(); onClose(); }}>
    <header className="ui-dialog-header">
      <h2 id={titleId}>{title}</h2>
      {variant === 'drawer' && <button type="button" className="btn btn-ghost btn-sm" onClick={onClose}>关闭</button>}
    </header>
    <div className="ui-dialog-body">{children}</div>
    {footer && <div className="ui-dialog-footer">{footer}</div>}
  </dialog>;
}

export function Dialog({ open, ...rest }: DialogProps) {
  if (!open) return null;
  return <DialogSurface {...rest} />;
}

export function Drawer(props: Omit<DialogProps, 'variant'>) {
  return <Dialog {...props} variant="drawer" />;
}

interface ConfirmDialogProps {
  open: boolean;
  title: string;
  description: ReactNode;
  confirmLabel?: string;
  cancelLabel?: string;
  tone?: 'primary' | 'danger';
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}

export function ConfirmDialog({
  open, title, description, confirmLabel = '确认', cancelLabel = '取消',
  tone = 'primary', busy = false, onConfirm, onCancel,
}: ConfirmDialogProps) {
  return <Dialog open={open} onClose={() => { if (!busy) onCancel(); }} title={title} className="suite-confirm-dialog"
    footer={<>
      <button type="button" className="btn btn-secondary" disabled={busy} onClick={onCancel}>{cancelLabel}</button>
      <button type="button" className={`btn ${tone === 'danger' ? 'btn-danger' : 'btn-primary'}`} disabled={busy} onClick={onConfirm}>{confirmLabel}</button>
    </>}>
    <div className="suite-confirm-body">{description}</div>
  </Dialog>;
}
