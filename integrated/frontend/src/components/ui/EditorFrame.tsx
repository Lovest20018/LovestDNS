import type { ReactNode } from 'react';

interface Props {
  title: string;
  modes?: ReactNode;
  onCopy: () => void;
  onDownload: () => void;
  onHistory: () => void;
  onSave: () => void;
  saveDisabled?: boolean;
  children: ReactNode;
}

export function EditorFrame({ title, modes, onCopy, onDownload, onHistory, onSave, saveDisabled, children }: Props) {
  return <section aria-label={title} className="ui-editor">
    <div className="ui-editor-toolbar" role="group" aria-label={title}>
      {modes}
      <button type="button" className="btn btn-secondary btn-sm" onClick={onCopy}>复制</button>
      <button type="button" className="btn btn-secondary btn-sm" onClick={onDownload}>下载</button>
      <button type="button" className="btn btn-secondary btn-sm" onClick={onHistory}>历史</button>
      <button type="button" className="btn btn-primary btn-sm" onClick={onSave} disabled={saveDisabled}>保存</button>
    </div>
    {children}
  </section>;
}
