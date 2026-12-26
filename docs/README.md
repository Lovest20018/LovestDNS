# LovestDNS 文档目录

当前源码版本（`v1.0.0`）已正式发布，支持 Debian 12 / 13 amd64。可从 [GitHub Releases](https://github.com/Lovest20018/LovestDNS/releases/tag/v1.0.0) 下载安装器、原生包和校验文件。

## 安装与使用

- [与上游 PaoPaoDNS 的区别](paopaodns-comparison.md)（共同能力、默认解析行为、部署与维护差异）
- [用 LovestDNS 替换 PaoPaoDNS](paopaodns-comparison.md#用-lovestdns-替换-paopaodns)（离线复制、首次导入、并行测试、切换与恢复原容器）
- [v1.0.0 发行说明](releases/v1.0.0.md)：主要功能、新装与迁移入口。
- [Debian 原生部署](lovestdns-native-deployment.md)：安装、命名实例、离线包、端口分配、规则更新与主机维护。
- [解析概览与 DNS 过滤](dns-filtering.md)：查询记录、趋势统计、拦截订阅、白名单订阅与放行追踪。
- [DNS 诊断](dns-diagnostics.md)：主动查询、多链路对照、健康检查与报告导入导出。
- [已知限制与后续工作](roadmap.md)：当前适用范围、恢复边界与后续计划。

## 开发、接口与运维

- [开发、构建与测试](../integrated/README.md)：本地开发、前后端测试与原生验收。
- [源码分区与发布](project-layout.md)：仓库目录职责、构建清单与 GitHub Actions 工作流。
- [脚本索引](../scripts/README.md)：构建、打包、版本校验与浏览器端到端测试入口。
- [组件构建](../packaging/components/README.md) 与 [组件补丁候选](../packaging/components/patches/README.md)：锁定组件和可选源码补丁说明。另见[第三方许可声明](../packaging/components/THIRD-PARTY.md)。
- [前端依赖](frontend-dependencies.md)：前端锁定依赖、安全审计策略与构建来源清单。
- [控制面容量边界](control-capacity.md)：诊断并发锁、维护 IPC 限制与 cgroup 内存缓存预算。
- [验证范围](verification.md) 与 [公开材料管理](publication-privacy.md)：公开仓库测试边界与隐私扫描钩子。
