import type { ReactNode } from 'react';
import { Copy, Download } from 'lucide-react';
import { copyTextFromPage } from '../../copyText';
import { downloadText } from '../../downloadText';
import { useToast } from '../../useToast';

interface Props {
  file: string;
  content: string;
  loaded: boolean;
  toolbar: ReactNode;
  scope?: ReactNode;
  children: ReactNode;
}

export function EditorFrame({ file, content, loaded, toolbar, scope, children }: Props) {
  const { showToast, ToastComponent } = useToast();
  async function copy() {
    const copied = await copyTextFromPage(content);
    showToast(copied ? '已复制到剪贴板' : '无法自动复制，请选择文本手动复制或下载文件。');
  }
  return <section className="editor-frame" aria-label={file}>
    {toolbar}
    <div className="editor-body">{children}</div>
    <footer className="suite-editor-actions">
      {scope ?? <code>{file}</code>}
      <button type="button" className="btn btn-secondary btn-sm" disabled={!loaded} onClick={() => void copy()}><Copy size={14} />复制</button>
      <button type="button" className="btn btn-secondary btn-sm" disabled={!loaded} onClick={() => { downloadText(content, file); showToast('文件已下载'); }}><Download size={14} />下载</button>
    </footer>
    {ToastComponent}
  </section>;
}
