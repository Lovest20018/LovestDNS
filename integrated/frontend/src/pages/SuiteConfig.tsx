import { useCallback, useEffect, useRef } from 'react';
import { useSuiteConfig } from '../suiteContext';
import { Empty } from '../components/SuiteUI';
import ConfigState from '../components/ConfigState';
import SuiteMaintenance from '../components/SuiteMaintenance';
import ConfigVerification from '../components/ConfigVerification';
import './SuitePage.css';
import './HomeWorkflow.css';

export default function SuiteConfig() {
  const { caps } = useSuiteConfig();
  const applyHeading = useRef<HTMLHeadingElement>(null);
  const focusApply = useCallback(() => {
    applyHeading.current?.focus({ preventScroll: true });
    applyHeading.current?.scrollIntoView({ block: 'start' });
  }, []);
  useEffect(() => {
    if (!caps) return;
    let frame = 0;
    const sync = () => {
      cancelAnimationFrame(frame);
      const [path, query] = window.location.hash.split('?');
      const params = new URLSearchParams(query);
      const applying = params.get('tab') === 'apply' && (path === '#/config' || (path === '#/system' && !params.has('component')));
      if (applying) frame = requestAnimationFrame(focusApply);
      if (path === '#/config' && params.get('tab') === 'changes') frame = requestAnimationFrame(() => {
        const changes = document.getElementById('config-changes');
        changes?.focus({ preventScroll: true });
        changes?.scrollIntoView({ block: 'start' });
      });
    };
    sync();
    window.addEventListener('hashchange', sync);
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener('hashchange', sync);
    };
  }, [caps, focusApply]);
  if (!caps) return <Empty title="等待 DNS 实例连接">连接后可读取和编辑配置。</Empty>;
  return <div className="suite-page">
    <nav className="suite-local-links" aria-label="配置操作"><a className="btn btn-secondary btn-sm" href="#/config?tab=apply" onClick={() => {
      if (window.location.hash === '#/config?tab=apply') focusApply();
    }}>前往应用配置</a><a className="btn btn-secondary btn-sm" href="#/system?tab=history">配置历史与恢复</a></nav>
    <ConfigState />
    <section className="suite-config-workflow" aria-labelledby="config-apply">
      <h2 id="config-apply" ref={applyHeading} tabIndex={-1}>应用配置</h2>
      <SuiteMaintenance caps={caps} mode="config" />
      <ConfigVerification />
    </section>
  </div>;
}
