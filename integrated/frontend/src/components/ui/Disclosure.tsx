import { useState } from 'react';
import type { ReactNode } from 'react';

export function Disclosure({ title, children, open, defaultOpen = false, onOpenChange }: {
  title: ReactNode; children: ReactNode; open?: boolean; defaultOpen?: boolean; onOpenChange?: (open: boolean) => void;
}) {
  const [localOpen, setLocalOpen] = useState(defaultOpen);
  const expanded = open ?? localOpen;
  return <details open={expanded} className="ui-disclosure">
    <summary onClick={event => {
      event.preventDefault();
      if (open === undefined) setLocalOpen(!expanded);
      onOpenChange?.(!expanded);
    }}>{title}</summary>
    <div>{children}</div>
  </details>;
}
