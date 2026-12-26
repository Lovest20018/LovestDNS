import { useEffect, useRef, useState } from 'react';
import { errorText, suiteFetch, type TemplateDiagnostic } from '../suiteApi';
import { Notice, Section } from './SuiteUI';
import CopyableText from './CopyableText';
import './CompatibilityTemplates.css';

const size = (value: number) => value > 0 && value < 104858 ? '<0.1 MiB' : (value / 1048576).toLocaleString('zh-CN', { maximumFractionDigits: 1 }) + ' MiB';

function MemoryAdvice({ memory: m }: { memory: NonNullable<TemplateDiagnostic['redis_memory']> }) {
  return <Notice tone={m.memory_risk ? 'warning' : 'info'}>
    {m.memory_risk && <strong>恢复后可能淘汰大量缓存。 </strong>}
    {m.used_memory_bytes === null ? '暂未取得已用内存' : '当前缓存已用 ' + size(m.used_memory_bytes)}
    {m.current_maxmemory_bytes !== null && (m.current_maxmemory_bytes ? '，旧模板上限为 ' + size(m.current_maxmemory_bytes) : '，旧模板未设上限')}，
    当前预算（{m.cache_budget_mb} MiB{m.redis_maxmemory_mb ? `，已设 REDIS_MAXMEMORY_MB=${m.redis_maxmemory_mb}` : ''}）下内置模板上限预计为 {size(m.target_maxmemory_bytes)}。
    {m.memory_risk && <>{m.recommended_redis_maxmemory_mb
      ? <>建议先在主机环境文件中设置 <code>REDIS_MAXMEMORY_MB=&quot;{m.recommended_redis_maxmemory_mb}&quot;</code>{m.recommended_budget_mb ? <>（或将 <code>CACHE_BUDGET_MB</code> 提高至 <b>{m.recommended_budget_mb}</b>）</> : null}。</>
      : m.recommended_budget_mb && <>建议先在主机环境文件中将 <code>CACHE_BUDGET_MB</code> 提高至 <b>{m.recommended_budget_mb}</b>。</>}
      请核实主机和服务的可用内存，在主机上重新检查预算后再执行恢复命令。</>}
  </Notice>;
}

export default function CompatibilityTemplates({ names }: { names: string[] }) {
  const [items, setItems] = useState<TemplateDiagnostic[]>();
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const scroll = () => {
      if (!location.hash.endsWith('#compatibility-templates')) return;
      panel.current?.focus({ preventScroll: true });
      panel.current?.scrollIntoView({ block: 'start' });
    };
    const frame = requestAnimationFrame(scroll);
    window.addEventListener('hashchange', scroll);
    return () => { cancelAnimationFrame(frame); window.removeEventListener('hashchange', scroll); };
  }, []);
  useEffect(() => {
    const request = new AbortController();
    void suiteFetch<{ templates: TemplateDiagnostic[] }>('/api/v1/runtime/compatibility-templates', { signal: request.signal })
      .then(result => { if (!request.signal.aborted) setItems(result.templates); })
      .catch(e => { if (!request.signal.aborted) setError(errorText(e)); });
    return () => request.abort();
  }, [attempt]);
  return <div ref={panel} id="compatibility-templates" tabIndex={-1} aria-label="兼容模板处理建议">
    <Section title="兼容模板处理建议" actions={<button className="btn btn-secondary btn-sm" disabled={!items && !error}
      onClick={() => { setError(''); setItems(undefined); setAttempt(attempt + 1); }}>重新检查</button>}>
      <p>启动时保留了旧模板 {names.join('、')}。如需使用内置设置，请先比较差异，再在主机上执行命令。命令会备份旧文件并重启实例，解析会短暂中断。</p>
      {error ? <Notice tone="warning">{error}</Notice> : !items ? <p role="status">正在比较模板…</p>
        : !items.length && <p>磁盘上已没有需要恢复的旧模板，请核对最近一次重启时间。</p>}
      {items?.map(item => <article key={item.name}>
        <h4>{item.name}</h4>
        {item.redis_memory && <MemoryAdvice memory={item.redis_memory} />}
        <details><summary>查看差异（− 内置模板 / + 旧模板）</summary>
          {item.semantic_diff.length ? <pre>{item.semantic_diff.map((line, i) =>
            <span key={i} data-kind={line.kind}>{{ add: '+ ', remove: '- ', same: '  ' }[line.kind]}{line.text}</span>)}</pre>
            : <p className="suite-note">忽略注释和空行后没有差异。</p>}
          <p className="suite-note">完整差异可在主机上查看 <code>{item.command.replace(' reset ', ' diff ')}</code></p>
        </details>
        {item.redis_memory && <p className="suite-note">网页按服务启动时的预算估算。调整环境文件后，请在主机运行 <code>{item.command.split(' reset ')[0]} status</code> 核对结果。</p>}
        <CopyableText text={item.command} fileName={item.name + '-reset.txt'} />
      </article>)}
    </Section>
  </div>;
}
