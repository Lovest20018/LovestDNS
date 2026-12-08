# LovestDNS

LovestDNS 基于 [PaoPaoDNS](https://github.com/kkkgo/PaoPaoDNS)，将 DNS 解析、缓存观测、规则分流、去广告过滤和运行诊断整合到一个独立的 Web 控制台，支持 Debian 原生 systemd 部署与源码构建的集成容器。

[下载 v0.2.7](https://github.com/Lovest20018/LovestDNS/releases/tag/v0.2.7) · [安装与升级](docs/lovestdns-native-deployment.md) · [发行说明](docs/releases/v0.2.7.md) · [全部文档](docs/README.md)

## 控制台结构

WebUI 采用单主侧栏与统一顶部页签结构，支持明亮 / 深色 / 跟随系统外观、侧栏折叠与移动端自适应，浏览器通过管理员密码建立会话；外部程序使用只读 API Token 时对应 `observer` 角色。前端根据服务端返回的权限显示可用入口：

| 分区 | 子页签与主要能力 |
| --- | --- |
| **概览** | 核心进程状态、监听入口、本机解析测试、解析概览趋势与排行、最近拦截 |
| **域名分流** | 强制转发、DNSCrypt、强制递归、自定义 CN 域名标记、前述域名列表支持文本和可视化编辑；BT Tracker 列表仅支持文本编辑 |
| **查询与诊断** | 查询记录、主动查询、UDP/TCP 链路对照、可选网关观测 |
| **广告过滤** | 拦截记录、订阅与规则、放行列表（AdGuard Home 常用语法与命中来源追踪） |
| **解析配置** | 运行参数、配置状态与应用、TTL 规则、高级配置文件（`custom_env.ini` / `custom_mod.yaml` / `unbound_custom.conf`） |
| **维护** | 运行状态、组件日志、缓存与快照、配置历史（差异对比与恢复） |
| **系统设置** | 服务信息、软件更新、外部接入、可选网关联动、来源设备 |

## 核心特性

- **实时状态与缓存观测**：集中查看核心与辅助组件状态、两路 Unbound 缓存命中率、Redis 内存占用与持久化快照。
- **结构化配置与安全变更**：网页编辑运行参数、域名分流、TTL 与高级配置，提供文本 / 可视化双模式、未保存草稿保护、配置历史差异对比与按版本恢复。
- **查询记录与链路诊断**：按需开启入口查询记录，支持按来源设备、IP、域名、记录类型与响应码筛选（单设备可关联多 IPv4/IPv6，Debian 原生版支持 MAC 关联提示）；支持主动查询、多链路对照与诊断报告导入导出。
- **DNS 去广告过滤**：含 MosDNS 过滤扩展的构建支持本地规则、拦截与白名单订阅预览复核、精确放行及命中来源追踪。[使用说明](docs/dns-filtering.md)
- **受控软件更新与专用代理**：在网页检查、确认并安装官方发行包，默认使用正式版通道（预览版需主动选择，默认不自动安装），支持更新专用 HTTP CONNECT / SOCKS5 代理。
- **可选联动与 API**：支持可选 LovestGateway 只读观测联动与版本化 `/api/v1/` 外部接入；独立部署时功能完整。

## 安装

正式发行包支持 **Debian 12 / 13、amd64、systemd**，运行时无需 Docker。其他架构暂不提供发行包。

```sh
curl -fL https://github.com/Lovest20018/LovestDNS/releases/download/v0.2.7/install.py -o install.py
curl -fL https://raw.githubusercontent.com/Lovest20018/LovestDNS/main/.env.native.example -o lovestdns-install.env
chmod 600 lovestdns-install.env
nano lovestdns-install.env
sudo python3 install.py --version 0.2.7 --config ./lovestdns-install.env
sudo lovestdnsctl health
```

默认 DNS 监听 `0.0.0.0:53/UDP+TCP`，网页监听 `127.0.0.1:8123`。需要局域网访问时，在配置文件中把 `WEB_BIND_ADDRESS` 设为主机内网 IP。首次登录使用安装时生成的管理员密码，登录后必须修改；主机可用 `sudo lovestdnsctl password` 重设。

安装器核对归档及包内文件摘要；使用 `--package` 安装离线归档时会先复制到私有临时目录再执行 SHA-256 校验与解包。新装遇到端口占用会退出并保留已有服务；系统依赖通过 Debian 软件源安装，Python 依赖随包离线提供。命名实例、离线包、旧数据迁移和回退步骤见[原生部署说明](docs/lovestdns-native-deployment.md)。

## 升级与更新代理

在 **系统设置 → 软件更新**（v0.2.1 位于 **维护 → 软件更新**） 检查并确认升级。v0.1.0 的入口在 **设置 → 服务信息 → 软件更新**。安装前备份现有配置与数据，DNS 和网页会短暂重启。失败时尝试恢复原版，关闭网页后主机继续执行任务。

在同一页的 **更新通道与代理**（v0.2.1 位于 **设置 → 更新通道与代理**） 选择正式版或预览版，配置直连、HTTP CONNECT 或 SOCKS5。v0.1.0 在软件更新卡片中提供“更新网络与通道”。该代理只用于版本信息、校验文件和软件安装包，SOCKS5 由代理解析目标域名。DNS 分流和规则更新使用各自配置。

旧版本无法直连 GitHub 时，可先传入已校验的安装包升级一次，再配置更新代理。主机升级保留实际实例名：

```sh
sudo python3 install.py --version 0.2.7 --instance <实例名>
```

默认实例省略 `--instance`。摘要以同一 Release 附件为准，旧版本与新版本的摘要不能混用。

## 使用范围

- LovestDNS 面向小规模家庭与局域网 DNS。Docker 提供[源码构建兼容方案](docs/lovestdns-pve-deployment.md)，当前没有公开预构建镜像。
- 查询记录默认关闭；逐请求缓存命中、实际分流路径缺少证据时显示未知。
- 软件更新需用户确认。升级备份由主机管理，应保留可用回退点和足够磁盘空间。
- 正常失败恢复与回退已验证；强制终止、断电各阶段及长期负载仍有[已知限制](docs/roadmap.md)，不宣称全面性能提升。

## 开发与项目结构

| 目录 | 用途 |
| --- | --- |
| `integrated/` | 当前 Web 前端、API、观测与维护运行时 |
| `packaging/native/` | Debian 安装、升级、回退和原生适配 |
| `packaging/components/` | 固定组件来源、补丁与构建 |
| `scripts/` | 构建、回归、契约导出与隔离验收 |
| `docs/` | 当前使用和开发文档；历史方案集中在 `docs/archive/` |
| `web/`、`packaging/legacy/` | 冻结的旧独立 WebUI 与兼容材料 |

[构建和测试](integrated/README.md) · [API 文档](docs/integration-api.md) · [验证范围](docs/verification.md) · [后续工作](docs/roadmap.md)

本地构建产物、真实配置、凭据、数据库和现场记录不进入公开源码。旧 WebUI 保留于独立的 [PaoPaoDNS-WebUI](https://github.com/Lovest20018/PaoPaoDNS-WebUI) 仓库；本仓库使用 [GNU GPLv3 许可](LICENSE)，保留上游归属与固定源码记录。
