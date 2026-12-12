# LovestDNS 文档目录

本目录仅保留当前正式版（`v0.2.8`）的使用、部署、接口与开发文档。

## 安装与使用

- [v0.2.8 发行说明](releases/v0.2.8.md)：当前版本更新内容与升级入口。
- [Debian 原生部署](lovestdns-native-deployment.md)：安装、命名实例、离线包、在线升级、更新代理、规则更新、备份与回退。
- [Docker / PVE 兼容部署](lovestdns-pve-deployment.md)：PVE Debian CT 源码构建与独立数据副本接入。
- [解析概览与 DNS 过滤](dns-filtering.md)：查询记录、趋势统计、拦截订阅、白名单订阅与放行追踪。
- [DNS 诊断](dns-diagnostics.md)：主动查询、多链路对照、健康检查、宿主机快照与报告导入导出。
- [可选 LovestGateway 联动](gateway-integration.md)：只读观测接入、连接记录与 FakeIP 映射查看。
- [已知限制与后续工作](roadmap.md)：当前适用范围、恢复边界与后续计划。

## 开发、接口与运维

- [开发、构建与测试](../integrated/README.md)：本地开发、前后端测试与 Docker 隔离验收。
- [源码分区与发布](project-layout.md)：仓库目录职责、构建清单与 GitHub Actions 工作流。
- [集成 API 与认证](integration-api.md)：`/api/v1/` 角色权限、端点索引、条件保存、维护任务与来源设备语义。
- [v1 API 提供方基线](contracts/v1/README.md)：OpenAPI 3.1 契约、确定性合成样例与漂移校验命令。
- [脚本索引](../scripts/README.md)：构建、打包、契约校验与浏览器端到端测试入口。
- [组件构建](../packaging/components/README.md) 与 [组件补丁候选](../packaging/components/patches/README.md)：锁定组件和可选源码补丁说明。
- [前端依赖](frontend-dependencies.md)：前端锁定依赖、安全审计策略与构建来源清单。
- [控制面容量边界](control-capacity.md)：诊断并发锁、维护 IPC 限制与 cgroup 内存缓存预算。
- [验证范围](verification.md) 与 [公开材料管理](publication-privacy.md)：公开仓库测试边界与隐私扫描钩子。
