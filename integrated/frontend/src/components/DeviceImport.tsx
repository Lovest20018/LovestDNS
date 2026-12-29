import { useState } from 'react';
import { Download, Upload } from 'lucide-react';
import { deviceCsv, previewImport, useSourceDevices } from '../sourceDevices';
import type { ImportOptions, ImportPreview } from '../sourceDevices';
import { errorText } from '../suiteApi';
import { Notice } from './SuiteUI';

const labels = { create: '新增', rename: '改名', fill: '补充 MAC', skip: '跳过', conflict: '冲突' };
const initial = { text: '', overwrite: false, fill_mac: true };

function download(csv: string, file: string) {
  const link = document.createElement('a');
  link.href = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }));
  link.download = file;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

export default function DeviceImport({ instance, onSaved }: { instance: string; onSaved: () => void }) {
  const { change, groups, loaded } = useSourceDevices();
  const [open, setOpen] = useState(false);
  const [options, setOptions] = useState<ImportOptions>(initial);
  const [preview, setPreview] = useState<ImportPreview>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const update = (changes: Partial<ImportOptions>) => {
    setOptions(current => ({ ...current, ...changes }));
    setPreview(undefined); setError(''); setMessage('');
  };
  const readFile = async (file: File) => {
    setBusy(true); update({ text: '' });
    try {
      if (file.size > 262144) throw new Error('文件超过 256 KiB，请分批导入');
      update({ text: new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer()) });
    } catch { setError('请使用不超过 256 KiB 的 UTF-8 CSV 文件，或直接粘贴表格。'); }
    finally { setBusy(false); }
  };
  const rows = preview?.rows ?? [];
  const count = (status: string) => rows.filter(row => row.status === status).length;
  const changes = count('create') + count('fill') + count('rename');
  const run = async () => {
    if (busy) return;
    setBusy(true); setError('');
    try {
      if (!preview) setPreview(await previewImport(instance, options));
      else {
        await change({ ...options, action: 'import', token: preview.token });
        setMessage('已保存 ' + changes + ' 行，跳过 ' + (rows.length - changes) + ' 行。');
        setPreview(undefined); setOptions(initial); setOpen(false); onSaved();
      }
    } catch (reason) { setPreview(undefined); setError(errorText(reason)); }
    finally { setBusy(false); }
  };
  const addresses = groups.reduce((n, g) => n + g.addresses.length, 0);
  return <>
    <div className="suite-button-row source-exchange">
      <button type="button" className="btn btn-secondary btn-sm" aria-expanded={open} disabled={!loaded || busy}
        onClick={() => { setOpen(!open); update(initial); }}><Upload size={15} />{open ? '关闭导入' : '导入 / 批量编辑'}</button>
      <button type="button" className="btn btn-ghost btn-sm" disabled={!loaded || !addresses}
        onClick={() => download(deviceCsv(groups), 'lovestdns-devices.csv')}><Download size={15} />导出 CSV（{addresses} 个地址）</button>
    </div>
    {message && <p role="status" className="suite-note">{message}</p>}
    {open && <section className="source-add-form source-import">
      <div className="suite-button-row"><h3>导入设备档案</h3>
        <button type="button" className="btn btn-ghost btn-sm" onClick={() => download(deviceCsv([]), 'devices-template.csv')}>下载模板</button>
      </div>
      <p className="suite-note">按 IP、MAC、备注三列粘贴 Excel 数据，或选择 UTF-8 CSV。MAC 可留空。每次最多 1000 行。批量改名可先导出再编辑。</p>
      <input type="file" accept=".csv,.tsv,text/csv" disabled={busy} aria-label="选择设备文件"
        onChange={event => { const file = event.target.files?.[0]; event.target.value = ''; if (file) void readFile(file); }} />
      <textarea className="form-input" rows={4} aria-label="设备表格" spellCheck={false} disabled={busy}
        placeholder={'IP,MAC,备注\n192.168.1.8,02:11:22:33:44:55,书房打印机'}
        value={options.text} onChange={event => update({ text: event.target.value })} />
      <div className="suite-button-row">
        <label><input type="checkbox" disabled={busy} checked={options.fill_mac}
          onChange={event => update({ fill_mac: event.target.checked })} /> 补充已有设备缺少的档案 MAC</label>
        <label><input type="checkbox" disabled={busy} checked={options.overwrite}
          onChange={event => update({ overwrite: event.target.checked })} /> 覆盖已有备注</label>
      </div>
      <p className="suite-note">按 IP 匹配。同名设备不会合并。导入的 MAC 仅供核对，无法替代现场确认。冲突行会跳过。</p>
      {preview && <>
        <p role="status">共 {rows.length} 行 · {Object.entries(labels).map(([key, label]) => label + ' ' + count(key)).join(' · ')}</p>
        <div className="source-preview" tabIndex={0}><table>
          <thead><tr><th>行</th><th>IP / MAC</th><th>导入备注</th><th>已有备注</th><th>处理方式</th></tr></thead>
          <tbody>{rows.map(row => <tr key={row.line}>
            <td>{row.line}</td><td>{row.ip}<br />{row.mac}</td><td>{row.name || '—'}</td><td>{row.current || '—'}</td>
            <td>{row.error ? <strong>{row.error}</strong> : labels[row.status]}
              {row.save_mac && row.status === 'rename' && '并补充 MAC'}
              {row.name && row.current && row.name !== row.current && !options.overwrite && !row.error && '，保留原备注'}</td>
          </tr>)}</tbody>
        </table></div>
      </>}
      {error && <Notice tone="error">{error}</Notice>}
      <div className="suite-button-row">
        <button type="button" className="btn btn-primary btn-sm" disabled={busy || !options.text.trim() || (!!preview && !changes)}
          onClick={() => void run()}>{busy ? '处理中…' : preview ? '确认导入 ' + changes + ' 行' : '预览导入'}</button>
        <button type="button" className="btn btn-ghost btn-sm" disabled={busy} onClick={() => update(initial)}>清空输入</button>
      </div>
    </section>}
  </>;
}
