<p align="center">
  <img src="integrated/frontend/public/lovestdns-icon.svg" alt="LovestDNS" width="72" height="72">
</p>

<h1 align="center">LovestDNS</h1>

<p align="center">
  <strong>面向家庭和小型局域网的原生 DNS 服务器，自带中文 Web 控制台。</strong>
</p>

<div align="center">

[下载 v1.0.0](https://github.com/Lovest20018/LovestDNS/releases/tag/v1.0.0) · [部署与运维指南](docs/lovestdns-native-deployment.md) · [发行说明](docs/releases/v1.0.0.md) · [与 PaoPaoDNS 的区别](docs/paopaodns-comparison.md) · [v1.0.1-rc.1 候选说明](docs/releases/v1.0.1-rc.1.md) · [全部文档](docs/README.md)

</div>

LovestDNS 在本机完成 Unbound 递归解析与 Redis 持久化缓存，并支持按域名选择 DNSCrypt 加密转发、指定上游转发和本地广告过滤。遇到网页打不开、某台设备解析变慢或过滤误拦截时，可以直接在中文 Web 控制台按设备和域名追踪请求路径，再决定调整哪条规则。

> **v1.0.0 正式版** 面向 **Debian 12 / 13（amd64）**，以原生 systemd 服务运行，安装与运行**无需 Docker**。
>
> - **准备全新安装？** 直接查看[系统要求](#系统与资源要求)与[首次安装](#首次安装到-debian)（离线主机见[离线安装](docs/lovestdns-native-deployment.md#离线安装)）。
> - **正在运行 PaoPaoDNS？** 先看[与 PaoPaoDNS 的区别与迁移](#与-paopaodns-的区别与迁移)，再按[完整迁移步骤](docs/paopaodns-comparison.md#用-lovestdns-替换-paopaodns)准备数据并切换客户端。

## 先看你想解决什么问题

| 遇到的情况 | 在控制台怎么处理 |
| --- | --- |
| 手机能打开网站，电视或某台设备却不行 | 在 **查询与诊断 → 查询记录** 开启记录并复现问题，按来源设备和域名筛选，对照响应码、耗时与实际解析路径，或用主动查询对照多条上游链路。 |
| 开启广告过滤后，某个应用无法登录 | 在 **广告过滤 → 拦截记录** 查看命中的订阅和规则原文，按需临时（10 分钟）或永久放行。精确放行作用于本实例全部设备，等客户端缓存过期后复测。 |
| 内网域名需要交给指定服务器解析 | 在 **域名分流** 配置转发目标和域名列表，保存后按配置自动监听重载，再用主动查询核对应答。 |
| 想知道为什么偶尔解析很慢 | 在 **概览** 点击耗时 ≥ 1 秒的慢查询下钻，对照 MosDNS 内存缓存、Unbound 递归和上游转发耗时。 |
| 改完配置后解析异常 | 在 **维护 → 配置历史** 比较历史差异并按需恢复；主配置改动均带并发版本校验和草稿保护。 |

> 查询记录与广告过滤**默认关闭**。开启查询记录后，最多保留 24 小时或 10 万条（先达到者生效）。经路由器 NAT 转发时，来源 IP 可能统一显示为路由器地址；缺乏路径证据的记录会如实显示“未知”。

## 工作方式与解析模式

```mermaid
flowchart LR
    Client["局域网设备 / 路由器"] -->|"53 (UDP/TCP)"| Entry{"解析模式"}
    Entry -->|"分流模式 (默认 CNAUTO=yes)"| MosDNS["MosDNS 入口<br/>广告过滤 · 内存缓存 · 域名分流"]
    MosDNS -->|"命中拦截"| Block["直接应答<br/>空 IP / NXDOMAIN / REFUSED"]
    MosDNS -->|"国内 / 强制递归"| UnboundRaw["Unbound 本地递归"]
    MosDNS -->|"境外 / 强制加密"| UnboundFwd["Unbound 转发缓存"] --> DNSCrypt["DNSCrypt 加密上游"]
    MosDNS -->|"指定转发"| Custom["自定义上游 / 内网 DNS"]
    Entry -->|"纯递归模式 (CNAUTO=no)"| UnboundRaw
    UnboundRaw <--> Redis[("Redis 持久化缓存<br/>DB 0 / DB 1")]
    UnboundFwd <--> Redis
```

- **分流模式（默认 `CNAUTO=yes`）**：由 MosDNS 接收请求，按规则选择 Unbound 本地递归、DNSCrypt 加密转发或指定上游。支持启用广告过滤，命中拦截规则时在查缓存前直接应答。
- **纯递归模式（`CNAUTO=no`）**：由 Unbound 直接应答，适合为其他 DNS 服务提供上游递归。此模式绕过 MosDNS 分流和广告过滤。

两种模式均支持 Redis 持久化缓存与定期规则库更新。详见[解析路径与诊断说明](docs/dns-diagnostics.md)和[解析概览与 DNS 过滤](docs/dns-filtering.md)。

## 系统与资源要求

| 项目 | 要求与说明 |
| --- | --- |
| 操作系统 | **Debian 12 / 13（amd64，systemd）**，已完成新装、重启、升级与回退验证。Ubuntu 22.04 / 24.04 / 26.04 LTS 处于实验阶段，尚待实机验证；暂不提供 ARM 原生包。 |
| 权限与依赖 | 安装与主机维护需 `root` / `sudo` 及发行版自带的 `/usr/bin/python3`。在线安装会自动用 `apt` 补齐 `python3-venv`、`iproute2`、`procps`、`xz-utils`、`ca-certificates`、`bash`；Python 应用依赖由包内 wheels 离线安装。 |
| 内存与缓存 | 配置样例默认 `MEMORY_MAX_MB="6144"`、`CACHE_BUDGET_MB="4096"` 仅代表上限；运行时会按宿主机可用内存与 cgroup 限额自动缩减预算。小内存主机（如 1–2 GB RAM）可直接调低两项参数（最低允许 `MEMORY_MAX_MB="512"`、`CACHE_BUDGET_MB="32"`）。 |
| 默认端口 | DNS：`0.0.0.0:53`（UDP/TCP）；Web 控制台：`127.0.0.1:8123`；分流模式内部端口：`127.0.0.1:5301–5304`（可通过 `INTERNAL_PORT_BASE` 调整）。 |

## 首次安装到 Debian

**1. 检查 53 端口占用。** 极简系统缺少 `ss` 时先安装 `iproute2`。建议将 DNS 绑定到服务器固定内网地址并限制局域网访问。

```sh
sudo ss -lntup 'sport = :53'
```

如遇到 `systemd-resolved` 等端口冲突，先查看[端口冲突处理](docs/lovestdns-native-deployment.md#端口冲突)。如需从现有 PaoPaoDNS 导入数据，必须在首次安装前准备好停写后的离线 `/data` 副本（安装完成后无法补做导入），详见[迁移步骤](docs/paopaodns-comparison.md#用-lovestdns-替换-paopaodns)。

**2. 下载安装器与同版本配置样例。** 在空目录执行，将 `DNS_BIND_ADDRESS` 改为服务器固定内网 IP；Web 控制台走 HTTP，建议保留 `WEB_BIND_ADDRESS="127.0.0.1"` 通过 SSH 端口转发访问。

```sh
set -e
curl -fL https://github.com/Lovest20018/LovestDNS/releases/download/v1.0.0/install.py -o install.py
curl -fL https://github.com/Lovest20018/LovestDNS/releases/download/v1.0.0/install.py.sha256 -o install.py.sha256
sha256sum -c install.py.sha256
curl -fL https://raw.githubusercontent.com/Lovest20018/LovestDNS/v1.0.0/.env.native.example -o lovestdns-install.env
chmod 600 lovestdns-install.env
vi lovestdns-install.env
```

**3. 安装并验证服务。** 安装器会自动下载原生包并校验 SHA-256 与包内文件清单。需要离线安装或部署多实例，请参阅[部署与运维指南](docs/lovestdns-native-deployment.md)。

```sh
sudo python3 install.py --version 1.0.0 --config ./lovestdns-install.env
sudo lovestdnsctl health
```

**4. 打开 Web 控制台并修改初始密码。** 无桌面服务器可在个人电脑上建立 SSH 隧道后访问 `http://127.0.0.1:8123`：

```sh
ssh -N -L 8123:127.0.0.1:8123 用户名@服务器地址
```

如需局域网直连，可将配置中的 `WEB_BIND_ADDRESS` 改为服务器固定内网 IP 并配合防火墙限制来源。首次访问登录页后，初始管理员密码保存在 `/var/lib/lovestdns/state/admin-password.initial`，登录后按提示修改；也可在服务器执行 `sudo lovestdnsctl password` 重置（会注销现有会话）。

**5. 先用单台设备验证，再全网切换。** 先把一台测试设备的 DNS 指向服务器内网地址，确认公网网站与内网域名解析正常后，再修改路由器 DHCP / DNS 下发配置。

## 日常运维与常用命令

默认实例使用 `lovestdnsctl` 管理（命名实例对应 `lovestdns-<名称>ctl`）：

| 命令 / 入口 | 用途 |
| --- | --- |
| `sudo lovestdnsctl status` / `health` | 查看 systemd 服务状态与 DNS/Web 健康检查 |
| `sudo lovestdnsctl restart` / `logs` | 重启实例服务 / 查看实例的 systemd 服务日志 |
| `sudo lovestdnsctl password` | 交互重置控制台管理员密码并注销已有会话 |
| `sudo lovestdnsctl rollback` | 回退到最近一次升级前保留的版本与数据快照 |
| `sudo lovestdnsctl prune --dry-run` | 预览可清理的历史备份与旧版本目录 |
| 控制台 **系统设置 → 软件更新** | 检查并在线升级原生包（与 `UPDATE` 控制的规则库自动更新相互独立） |

完整升级、回退、备份与卸载步骤见[主机维护、升级与回退](docs/lovestdns-native-deployment.md#主机维护与备份)。重要配置与数据目录请定期异机备份。

## 与 PaoPaoDNS 的区别与迁移

两者都支持 Unbound 递归、Redis 持久化缓存、DNSCrypt 加密转发与按域名分流；主要差别在于部署形态、日常管理与排障体验：

| 使用场景 | PaoPaoDNS | LovestDNS v1.0.0 |
| --- | --- | --- |
| 部署形态 | Docker / Compose 多架构镜像，挂载 `/data` | Debian amd64 原生包 + systemd 服务，自带中文 Web 控制台 |
| 配置与分流管理 | 修改容器环境变量、文本列表与配置文件 | 网页编辑、并发校验、差异预览与配置历史恢复 |
| 排查设备解析异常 | 查看组件日志与调试标记 | 按设备、域名、耗时筛选请求，查看解析路径并对照多条上游 |
| 处理广告误拦截 | 排查 Hosts 与自定义规则 | 预览过滤订阅、查看命中规则原文，按域名临时或永久放行 |
| 内网 PTR 反查 | 私网反查未命中时可能继续转发 | 默认启用内置私有反查区，已有内网 PTR 服务时需核对转发配置 |

- **继续使用 PaoPaoDNS**：依赖 ARM 镜像或现有 Docker/Compose 编排时更合适。
- **迁移到 LovestDNS**（概要步骤，详见[完整对照与迁移指南](docs/paopaodns-comparison.md)）：
  1. **保留原服务并离线复制**：记录容器变量和端口，短暂停写原容器后复制完整 `/data`，不要与新服务共用可写目录。
  2. **独立试运行**：优先在新主机或临时端口（如 `15353`，并避开 `5301–5304`）首次安装时传入 `--import-data` 导入副本，另行核对 Compose 环境变量。
  3. **验证后切换**：测通 UDP、TCP、内网域名、PTR 和指定转发后再切路由器 DNS，异常可随时切回原容器。

## 项目与许可

LovestDNS 是独立维护的开源项目，源自 [PaoPaoDNS](https://github.com/kkkgo/PaoPaoDNS)，保留其递归、缓存与分流核心思路，独立构建原生服务、Web 控制台与 MosDNS 过滤扩展。

本项目采用 [GNU GPLv3](LICENSE) 许可协议。锁定组件版本与第三方声明见[组件构建说明](packaging/components/README.md)与[第三方许可声明](packaging/components/THIRD-PARTY.md)。

**更多文档：** [文档目录](docs/README.md) · [源码结构](docs/project-layout.md) · [开发与构建](integrated/README.md) · [验证范围](docs/verification.md) · [已知限制](docs/roadmap.md)
