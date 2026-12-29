import { ExternalLink, Network, Server, ShieldCheck, TerminalSquare } from 'lucide-react';
import { useEffect, useState } from 'react';
import { useSuiteConfig } from '../suiteContext';
import { Section, Empty, Notice } from '../components/SuiteUI';
import { nativeMaintenanceCommands } from '../settingsIdentity';
import CopyableText from '../components/CopyableText';
import SourceDevices from '../components/SourceDevices';
import SoftwareUpdate from '../components/SoftwareUpdate';
import SoftwareUpdateNetwork from '../components/SoftwareUpdateNetwork';
import './SuitePage.css';

export default function SuiteDeploy() {
  const { caps } = useSuiteConfig();
  const readRoute = () => new URLSearchParams(window.location.hash.split('?')[1]);
  const [route, setRoute] = useState(readRoute);
  const tab = route.get('tab');
  useEffect(() => {
    const sync = () => setRoute(readRoute());
    window.addEventListener('hashchange', sync);
    return () => window.removeEventListener('hashchange', sync);
  }, []);
  useEffect(() => {
    const section = route.get('section') === 'commands' ? 'host-commands' : '';
    if (!section) return;
    const frame = requestAnimationFrame(() => {
      const element = document.getElementById(section);
      element?.focus({ preventScroll: true });
      element?.scrollIntoView({ block: 'start' });
    });
    return () => cancelAnimationFrame(frame);
  }, [route]);
  if (!caps) return <Empty title="等待 DNS 服务响应">连接后可查看服务版本和主机维护信息。</Empty>;
  const installed = caps.installation;
  const provenance = caps.provenance;
  const value = (text?: string | null) => text && text !== 'unknown' ? <code>{text}</code> : '未记录';
  const commands = nativeMaintenanceCommands(installed);
  return <div className="suite-page">
    {tab === 'updates' ? <>
      <SoftwareUpdate loadedVersion={caps.version} />
      <details className="suite-update-network-panel"><summary>更新通道与代理</summary><SoftwareUpdateNetwork /></details>
      <div className="suite-local-links"><a href="#/settings?tab=service&section=commands">查看主机命令</a></div>
    </> : tab === 'devices' ? <SourceDevices key={caps.instance_id} /> : <>
    <div className="suite-deploy-hero"><div><span className="suite-kicker">原生部署（systemd）</span><h2>{caps.name || 'LovestDNS'}</h2><p><code>{caps.version}</code> · DNS 配置端口 <code>{caps.dns_defaults.port}</code></p></div><Server size={46} /></div>
    <Notice tone="info">监听端口变更由主机处理。<a href="#/settings?tab=service&section=commands">查看主机命令</a></Notice>
    <Section title="当前实例" subtitle="实例身份与原生安装信息" icon={Network}><dl className="suite-kpi-list suite-detail-list">
      <div><dt>实例名称</dt><dd>{caps.name || '未记录'}</dd></div><div><dt>持久实例 ID</dt><dd>{value(caps.instance_id)}</dd></div>
      <div><dt>LovestDNS 版本</dt><dd>{caps.version}</dd></div><div><dt>服务管理</dt><dd>systemd</dd></div><div><dt>DNS 配置端口</dt><dd>{caps.dns_defaults.port} / UDP + TCP</dd></div>
      <div><dt>服务单元</dt><dd>{value(installed?.service_name)}</dd></div><div><dt>当前发布目录</dt><dd>{value(installed?.release_path)}</dd></div>
        <div><dt>数据目录</dt><dd>{value(installed?.data_dir)}</dd></div><div><dt>状态目录</dt><dd>{value(installed?.state_dir)}</dd></div>
      <div><dt>服务配置</dt><dd>{value(installed?.config_file)}</dd></div>
    </dl></Section>
    <details className="suite-build-details"><summary>构建与安装详情</summary><Section title="应用与前端" subtitle="安装文件中记录的构建来源" icon={ShieldCheck}><dl className="suite-kpi-list suite-detail-list">
        <div><dt>LovestDNS 版本</dt><dd>{caps.version}</dd></div><div><dt>API 版本</dt><dd>v{caps.api_version}</dd></div>
        <div><dt>应用源码提交</dt><dd>{value(provenance?.application.source_commit)}</dd></div><div><dt>前端源码提交</dt><dd>{value(provenance?.frontend.source_commit)}</dd></div>
        <div><dt>前端依赖安装</dt><dd>{provenance?.frontend.dependency_mode === 'npm-ci' ? '按锁定版本安装（npm ci）' : provenance?.frontend.dependency_mode === 'development-reuse' ? '复用开发依赖' : value(provenance?.frontend.dependency_mode)}{provenance?.frontend.working_tree_modified === true && ' · 构建时有未提交修改'}</dd></div>
        <div><dt>安装包 SHA-256</dt><dd>{value(installed?.receipt.status === 'recorded' ? installed.receipt.archive_sha256 : null)}</dd></div>
      </dl></Section>
    {installed?.receipt.status === 'mismatch' && <Notice tone="warning">安装收据与当前发布不一致，归档摘要暂不可确认。</Notice>}
    <Section title="组件与基础包" subtitle="包内声明；当前页面未核对实际进程文件" icon={ShieldCheck}><dl className="suite-kpi-list suite-detail-list">
      <div><dt>MosDNS 源码提交</dt><dd>{value(provenance?.native?.mosdns_commit)}</dd></div>
      <div><dt>MosDNS SHA-256</dt><dd>{value(provenance?.native?.mosdns_sha256)}</dd></div>
      <div><dt>规则种子清单 SHA-256</dt><dd>{value(provenance?.native?.rules_seed_sha256)}</dd></div>
      <div><dt>继承基础包版本</dt><dd>{value(provenance?.base_package.version)}</dd></div><div><dt>基础包 SHA-256</dt><dd>{value(provenance?.base_package.archive_sha256)}</dd></div>
      <div><dt>独立组件版本声明</dt><dd>{caps.core.components ? Object.entries(caps.core.components.versions).map(([name, version]) => <span key={name}><code>{name}: {version}</code>{' '}</span>) : '未记录'}</dd></div>
      <div><dt>组件清单 SHA-256</dt><dd>{value(caps.core.components?.lock_sha256)}</dd></div>
    </dl><details className="suite-debug"><summary>查看来源摘要与安装记录</summary><dl className="suite-kpi-list suite-detail-list">
      <div><dt>应用源码摘要</dt><dd>{value(provenance?.application.source_sha256)}</dd></div><div><dt>前端源码摘要</dt><dd>{value(provenance?.frontend.source_sha256)}</dd></div>
      <div><dt>前端构建清单摘要</dt><dd>{value(provenance?.frontend.manifest_sha256)}</dd></div><div><dt>当前安装清单摘要</dt><dd>{value(installed?.receipt.manifest_sha256)}</dd></div>
      <div><dt>安装时间</dt><dd>{installed?.receipt.status === 'recorded' && installed.receipt.installed_at !== null ? new Date(installed.receipt.installed_at * 1000).toLocaleString() : '未记录'}</dd></div>
      <div><dt>来源记录</dt><dd>{provenance?.application.method === 'native-source-build' ? '原生源码构建（native-source-build）' : value(provenance?.application.method)}</dd></div>
    </dl></details></Section></details>
    <div id="host-commands" tabIndex={-1}><Section title='宿主机维护命令' subtitle='对应当前实例；在主机终端执行' icon={TerminalSquare}>
      {commands ? <CopyableText text={commands} fileName="lovestdns-maintenance.txt" /> : <Notice tone="info">当前实例未提供可核对的维护命令，请使用安装时返回的控制命令。</Notice>}<p className="suite-muted">原生部署、更新与回退流程见项目 docs/lovestdns-native-deployment.md。核心升级需使用适配并验收过的 LovestDNS 版本；规则库按配置的更新周期处理。</p>
    </Section>
    </div><a className="suite-doc-link" href="https://github.com/Lovest20018/LovestDNS" target="_blank" rel="noreferrer"><ExternalLink size={15} />查看项目文档</a>
    </>}
  </div>;
}
