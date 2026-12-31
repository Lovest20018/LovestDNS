# LovestDNS 文档目录

当前源码版本（`v1.1.1`）为正式版，详见[发行说明](releases/v1.1.1.md)，面向 Debian 12 / 13 amd64。可从 [GitHub Releases](https://github.com/Lovest20018/LovestDNS/releases/tag/v1.1.1) 下载安装器、原生包和校验文件。

## 安装与运维

- [Debian 原生部署与运维](lovestdns-native-deployment.md)：系统要求、在线/离线安装、命名实例、端口分配、`lovestdnsctl` 命令速查、升级回退、卸载与规则自动更新。
- [来源设备导入、自动观测与可选的 RouterOS 配置](source-observations.md)
- [v1.1.1 发行说明](releases/v1.1.1.md)：国内并发解析 NXDOMAIN 共识、阶梯并发与尾延迟优化。
- [v1.1.0 发行说明](releases/v1.1.0.md)：主要更新、升级注意事项与验证入口。
- [v1.0.0 发行说明](releases/v1.0.0.md)：1.0 初始版本功能、全新安装与迁移入口。
- [已知限制与后续方向](roadmap.md)：当前适用范围、恢复边界与后续规划。

## 日常使用与排障

- [解析概览与 DNS 过滤](dns-filtering.md)：查询记录、趋势统计、拦截订阅、白名单订阅、应答方式与快速放行。
- [DNS 诊断与查询路径](dns-diagnostics.md)：主动查询、多链路对照、解析路径与缓存分层口径、兼容模板恢复。

## 从 PaoPaoDNS 迁移

- [与上游 PaoPaoDNS 的区别](paopaodns-comparison.md)：共同能力、默认解析行为、端口与模板兼容性差异。
- [用 LovestDNS 替换 PaoPaoDNS](paopaodns-comparison.md#用-lovestdns-替换-paopaodns)：停写复制、首次 `--import-data` 导入、并行验证、切换与切回原容器。

## 开发、构建与验证

- [开发、构建与测试](../integrated/README.md)：本地开发、前后端自动化测试与从源码构建原生包。
- [源码分区与发布](project-layout.md)：仓库目录职责、构建清单与 GitHub Actions 工作流。
- [脚本索引](../scripts/README.md)：构建、打包、版本校验、基准测试与浏览器端到端测试入口。
- [组件构建](../packaging/components/README.md) 与 [组件补丁候选](../packaging/components/patches/README.md)：锁定组件和可选源码补丁说明（另见[第三方许可声明](../packaging/components/THIRD-PARTY.md)）。
- [前端依赖与构建来源](frontend-dependencies.md)：前端锁定依赖、安全审计策略与构建来源清单。
- [控制面容量边界](control-capacity.md)：诊断并发锁、维护 IPC 限制与 cgroup 内存缓存预算。
- [验证范围与验收场景](verification.md) 与 [公开材料管理](publication-privacy.md)：公开仓库测试边界、持续验收场景与隐私扫描钩子。
