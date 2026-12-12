# LovestDNS

LovestDNS 基于 [PaoPaoDNS](https://github.com/kkkgo/PaoPaoDNS)，将 DNS 解析、缓存观测、域名分流、DNS 广告过滤、查询记录与链路诊断整合到一个独立的 Web 控制台，提供 **Debian 12 / 13 amd64 原生 systemd 发行包** 以及源码构建的 **Docker 集成容器**。

[下载 v0.2.8](https://github.com/Lovest20018/LovestDNS/releases/tag/v0.2.8) · [Debian 原生部署](docs/lovestdns-native-deployment.md) · [Docker / PVE 部署](docs/lovestdns-pve-deployment.md) · [发行说明](docs/releases/v0.2.8.md) · [全部文档](docs/README.md)

## 控制台概览

WebUI 采用单主侧栏与统一顶部页签布局，支持明亮 / 深色 / 跟随系统主题、侧栏折叠与移动端自适应。浏览器使用管理员密码建立服务端会话；外部程序使用只读 API Token 时对应 `observer` 角色，界面按实际权限显示入口：

| 分区 | 子页签与主要能力 |
| --- | --- |
| **概览** | 核心进程状态、监听入口、本机快速解析测试、1 小时 / 24 小时查询与拦截趋势及排行、最近拦截 |
| **域名分流** | 强制转发、DNSCrypt、强制递归、自定义 CN 域名标记（支持文本 / 可视化双模式编辑）与 BT Tracker 列表（文本编辑） |
| **查询与诊断** | 查询记录与多维筛选、主动查询、UDP/TCP 多链路对照、健康检查、诊断报告导入导出、可选网关观测 |
| **广告过滤** | 拦截记录与一键放行、本地规则与订阅预览复核、精确放行与白名单订阅 |
| **解析配置** | 基础运行参数、配置状态预览与应用、TTL 规则（文本 / 可视化编辑）、高级配置文件（`custom_env.ini` / `custom_mod.yaml` / `unbound_custom.conf`） |
| **维护** | 运行状态、组件日志、缓存与 Redis 快照、配置历史（差异对比与按版本恢复） |
| **系统设置** | 服务信息、软件更新与更新代理、外部接入（API 与可选网关联动开关）、网关联动配置、来源设备与 MAC 关联建议 |

## 核心特性

- **实时状态与缓存观测**：集中查看核心与辅助组件状态、两路 Unbound 缓存命中率、Redis 内存占用与持久化快照状态。
- **结构化配置与安全变更**：覆盖运行参数、域名分流、TTL 规则与高级配置，支持并发版本校验、未保存草稿保护、配置历史差异对比与按版本恢复。
- **查询记录与来源设备管理**：按需开启入口查询记录，支持按来源设备、IP、域名、记录类型与响应码筛选；单设备可绑定多个 IPv4/IPv6 地址，Debian 原生版支持直连 LAN 接口的 MAC 关联建议。
- **DNS 去广告与放行追踪**：含 MosDNS 过滤扩展的构建支持本地规则、拦截与白名单订阅预览复核、临时/永久精确放行，以及单条命中的订阅和规则原文追踪。[使用说明](docs/dns-filtering.md)
- **受控在线升级与专用代理**：在网页检查、核验并安装官方发行包，默认跟踪正式版通道（可按需切换预览通道），支持为更新流量单独配置 HTTP CONNECT 或 SOCKS5 代理；升级前自动备份，失败自动回退。
- **可选联动与版本化 API**：支持可选 LovestGateway 只读观测联动与 `/api/v1/` 集成 API（带 OpenAPI 3.1 契约）；独立部署时全部核心功能完整可用。

## 快速安装（Debian 12 / 13 amd64）

官方发行包面向 **Debian 12 / 13、Linux amd64、systemd**，运行时无需 Docker：

```sh
curl -fL https://github.com/Lovest20018/LovestDNS/releases/download/v0.2.8/install.py -o install.py
curl -fL https://raw.githubusercontent.com/Lovest20018/LovestDNS/main/.env.native.example -o lovestdns-install.env
chmod 600 lovestdns-install.env
nano lovestdns-install.env
sudo python3 install.py --version 0.2.8 --config ./lovestdns-install.env
sudo lovestdnsctl health
```

- 默认 DNS 监听 `0.0.0.0:53/UDP+TCP`，网页监听 `127.0.0.1:8123`。需要局域网访问时，在环境文件中将 `WEB_BIND_ADDRESS` 设为主机内网 IP。
- 首次登录使用安装时生成的管理员初始密码，登录后必须修改；主机端可随时执行 `sudo lovestdnsctl password` 重设。
- 安装器会核对归档与包内逐文件 SHA-256；离线 `--package` 安装会先复制到私有临时目录再执行校验与解包。系统依赖通过 Debian 软件源补齐，Python 应用依赖随包离线提供。
- 命名实例、离线安装、旧数据副本导入与主机回退步骤见 [Debian 原生部署](docs/lovestdns-native-deployment.md)。

## 在线升级与更新代理

- **网页升级**：在 **系统设置 → 软件更新** 点击检查更新，核对版本与发行说明后确认升级。升级前自动完成一致备份，DNS 与网页会短暂重启；失败时尝试恢复原版本，关闭浏览器不影响主机继续执行。
- **更新通道与代理**：在同一页的 **更新通道与代理** 选择正式版或预览版，并可单独配置直连、HTTP CONNECT 或 SOCKS5 代理（SOCKS5 由代理解析域名）。该配置仅用于软件更新，不影响 DNS 分流与规则更新。
- **命令行升级**：

```sh
sudo python3 install.py --version 0.2.8 --instance <实例名>
```

默认实例省略 `--instance`。离线包校验摘要以同一 Release 附件为准。

## 适用范围与边界

- 面向小规模家庭与局域网 DNS；Docker 部署提供[源码构建方案](docs/lovestdns-pve-deployment.md)，当前不发布预构建公共镜像。
- 查询记录默认关闭；逐请求缓存层、上游与分流路径在缺少直接证据时显示未知。
- 网页更新需管理员显式确认；本机升级备份与回退点不能替代异机备份。
- 运维恢复边界与后续计划见 [已知限制与后续工作](docs/roadmap.md)。

## 项目结构

| 目录 | 用途 |
| --- | --- |
| `integrated/` | Web 前端（React + TypeScript）、后端 Flask API、观测与维护运行时 |
| `packaging/native/` | Debian 原生 systemd 安装、升级、回退、恢复服务与运行适配 |
| `packaging/components/` | 锁定组件来源、补丁与构建脚本 |
| `packaging/integrated/` | Docker 集成版构建与镜像适配 |
| `scripts/` | 前端构建、原生打包、API 契约导出与自动化测试脚本 |
| `docs/` | 当前版本的使用、部署、API 与维护文档 |
| `web/`、`packaging/legacy/` | 冻结的独立基础服务检查点（供集成后端复用与来源校验） |

## 文档与开发

- **使用与部署**：[发行说明](docs/releases/v0.2.8.md) · [Debian 原生部署](docs/lovestdns-native-deployment.md) · [Docker / PVE 部署](docs/lovestdns-pve-deployment.md) · [解析概览与 DNS 过滤](docs/dns-filtering.md) · [DNS 诊断](docs/dns-diagnostics.md) · [可选网关联动](docs/gateway-integration.md)
- **开发与集成**：[开发与测试](integrated/README.md) · [集成 API](docs/integration-api.md) · [v1 API 契约](docs/contracts/v1/README.md) · [源码结构](docs/project-layout.md) · [脚本索引](scripts/README.md) · [验证范围](docs/verification.md)

本地构建产物、真实配置、凭据、数据库与现场记录不进入公开仓库。本项目采用 [GNU GPLv3 许可](LICENSE)，保留上游归属与固定源码记录。
