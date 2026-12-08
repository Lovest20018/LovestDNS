# LovestDNS Debian 原生部署

官方原生发行包面向 **Debian 12 / 13、Linux amd64、systemd**。DNS 核心、Web 控制台、指标采集器与维护服务由同一个 systemd 服务管理，运行时无需 Docker。安装包内包含固定上游核心二进制、隔离的 musl 运行库及离线 Python wheels，不覆盖系统 libc，也不依赖 chroot 或容器根文件系统。

## 在线安装与离线包入口

官方仓库为 `Lovest20018/LovestDNS`：

```sh
curl -fL https://github.com/Lovest20018/LovestDNS/releases/download/v0.2.7/install.py -o install.py
curl -fL https://raw.githubusercontent.com/Lovest20018/LovestDNS/main/.env.native.example -o lovestdns-install.env
chmod 600 lovestdns-install.env
nano lovestdns-install.env
sudo python3 install.py --config ./lovestdns-install.env
sudo lovestdnsctl health
sudo lovestdnsctl password
```

根目录 `install.py` 默认选择 `0.2.7`，按精确标签从 GitHub Release 下载 `lovestdns-native-debian-amd64.tar.gz` 及同名 `.sha256`，核对归档、清单和载荷后再执行包内安装器。可通过 `--version` 指定不含 `v` 的其他已发布版本。

仅下载并校验、不执行安装：

```sh
python3 install.py --download-only ./verified-release
```

使用已核对 SHA-256 的本地离线包安装（安装器会先将离线归档复制到私有临时目录再执行校验与解包）：

```sh
sudo python3 install.py --package ./lovestdns-native-debian-amd64.tar.gz --sha256 <已核对的SHA-256> --config ./lovestdns-install.env
```

- `--instance <名称>`：部署独立命名实例（例如 `--instance validation`）。
- `--import-data /path/to/offline-copy`：仅在首次安装且目标数据目录为空时导入已一致化的独立数据副本。
- 安装器不会主动停止宿主机上其他 DNS 或 Docker 服务，也不会直接读取正在运行的旧生产目录。

## 手动解压安装包

也可自行核对 SHA-256 并解压后调用包内安装器：

```sh
sha256sum -c lovestdns-native-debian-amd64.tar.gz.sha256
tar -xzf lovestdns-native-debian-amd64.tar.gz
cd lovestdns-0.2.7
cp native.env.example /root/lovestdns-install.env
chmod 600 /root/lovestdns-install.env
nano /root/lovestdns-install.env
sudo python3 install.py install --config /root/lovestdns-install.env
```

- 默认监听 DNS `0.0.0.0:53/UDP+TCP`、Web `127.0.0.1:8123`。局域网访问请在环境文件中将 `WEB_BIND_ADDRESS` 设为主机内网 IP。
- 新装遇端口占用会安全退出并保留现有服务。首次安装通过 `apt` 补齐 `python3-venv`、`inotify-tools`、`iproute2`、`procps`、`xz-utils`、`ca-certificates`、`bash` 等系统基础包；Python 应用依赖由包内 wheel 离线安装。
- 首次登录使用自动生成的初始管理员密码（存于私有状态目录），登录后必须修改；勾选“记住登录状态”最多保留 7 天。外部 API 使用独立的 `WEB_UI_TOKEN` 与只读 `SUITE_READ_TOKEN`（两者默认关闭外部接入）。

### 命名实例与多实例端口

```sh
sudo python3 install.py --instance validation install --config /path/to/private-test.env
sudo lovestdns-validationctl health
```

命名实例拥有独立的 `/opt/lovestdns-<名称>`、`/etc/lovestdns-<名称>`、`/var/lib/lovestdns-<名称>` 目录与 `lovestdns-<名称>ctl` 控制命令。同宿主机部署多个分流模式实例时，除使用不同的 DNS/Web 端口外，还需在实例环境文件中设置不同的 `INTERNAL_PORT_BASE`（取值 `1024–65500`，默认 `5301`，依次占用连续 4 个内部端口给 Unbound raw、DNSCrypt、DNSCrypt SOCKS 与 Unbound forward）。

## 目录布局与持久化数据

默认实例路径：

| 路径 | 说明 |
| --- | --- |
| `/opt/lovestdns/releases/` | 版本载荷与各版本独立 Python venv |
| `/opt/lovestdns/current` | 指向当前运行版本的符号链接 |
| `/opt/lovestdns/receipts/` | 各发布目录的安装收据（服务名、版本、清单与归档摘要） |
| `/etc/lovestdns/lovestdns.env` | 受限权限（`0600`）的实例启动参数与 API Token |
| `/var/lib/lovestdns/data` | DNS 配置、分流规则、规则库与 Redis RDB |
| `/var/lib/lovestdns/state` | 配置历史、实例身份、维护任务、查询记录与轮转日志 |
| `/var/lib/lovestdns/backups` | 升级前一致备份与回退时保留的被替换数据 |
| `/var/lib/lovestdns/updates` | 网页软件更新任务、专用代理配置、结果与最近 5 份私有安装日志 |

- systemd 仅在服务自身挂载命名空间内将 `/var/lib/lovestdns/data` 映射为 `/data` 并隔离 `/tmp`，不修改宿主机 `/etc/resolv.conf`，Web 也不挂载 Docker socket。
- 网页编辑的 `custom_env.ini` 仅用于 DNS 业务参数与规则变量；原生版禁止其覆盖 `PATH`、Python/动态加载器变量、服务目录、监听端口、`INTERNAL_PORT_BASE` 或 Web 认证等主机保留变量（主机级参数在 `/etc/lovestdns/lovestdns.env` 修改后执行 `sudo lovestdnsctl restart` 生效）。

## 规则数据自动更新

规则库更新与软件版本升级相互独立。环境变量 `UPDATE=daily/weekly/monthly` 控制根提示、GeoIP、BT Tracker 与全局标记数据的更新周期，`UPDATE=no` 关闭自动更新：

- 压缩源文件与根提示保存在 `/data/rule-assets`，解压后的活动文件仍位于 `/data`；用户自定义 Tracker 增补自动保留。
- 每轮下载先完成完整性与格式校验（根提示 MD5、其余三项 SHA-256、XZ 解压大小限制、GeoIP 格式及全局标记内嵌 SHA-512），仅允许白名单内的 HTTPS 上游与 CDN（支持 GitHub 内容 API 回退；配置 SOCKS5 时优先经代理下载，失败自动回退直连）。
- 校验失败保持当前活动规则；替换前获取维护锁并备份活动文件、暂停文件监听、原子替换并重载。加载失败尝试恢复旧文件，不停止 Redis 且不清空缓存。结果保存在 `state/rule-update.json`，可在 **维护 → 组件日志（updater）** 查看详情。

## 日常维护、升级与回退

### 网页在线升级

在 **系统设置 → 软件更新** 点击 **检查更新**，核对更新通道、目标版本与发行说明，确认后启动升级。网页仅提供升级到更新版本的操作：

- 默认跟踪 `Lovest20018/LovestDNS` 最新正式版（`stable` 通道），要求同时存在 amd64 发行包与 `.sha256` 文件；主动切换 `prerelease` 通道后可检查最近 20 个完整发行版（含预发布版）。
- 更新前绑定已校验摘要，安装由独立 systemd 单元（`lovestdns[-实例名]-update.path` / `-update.service`）在后台执行。升级期间暂停配置与维护写入，DNS 查询与状态读取仍可用；关闭浏览器不影响主机完成升级。
- 当前版本说明见 [v0.2.7 发行说明](releases/v0.2.7.md) · [已知限制](roadmap.md)。

### 更新通道与专用代理

在同一页的 **更新通道与代理** 区域选择正式版或预览版通道，并配置直连、HTTP CONNECT 或 SOCKS5 代理（仅接受 IPv4/IPv6 地址与端口，可选账号密码）：

- SOCKS5 由代理解析 GitHub 域名，HTTP 使用 CONNECT 并端到端校验目标站点 TLS 证书。
- 该代理仅作用于软件更新检查、校验文件与发行包下载，不影响主机网关、DNS 分流或规则库更新。
- 设置写入 `updates/network.json`（`0600` 权限），页面不回显已保存密码；保留在 `updates` 目录中，不随 `state` 回退被旧配置覆盖。

### 命令行升级与主机维护

```sh
# 在线升级指定版本（默认实例可省略 --instance）
sudo python3 install.py --version 0.2.7 --instance <实例名>

# 常用主机控制命令
sudo lovestdnsctl status
sudo lovestdnsctl health
sudo lovestdnsctl restart
sudo lovestdnsctl logs
sudo lovestdnsctl password
sudo lovestdnsctl api status
sudo lovestdnsctl upgrade /path/to/lovestdns-native-debian-amd64.tar.gz --sha256 <已核对的SHA-256>
sudo lovestdnsctl rollback
sudo lovestdnsctl prune --dry-run
```

- **事务与断电恢复**：升级先校验安装包与依赖，再停止当前实例并将配置、数据、状态与 unit 生成一致备份，每一步写入私有 `/opt/lovestdns/transaction.json`。若升级途中意外断电，开机时 `lovestdns-recovery.service` 会先于主服务恢复未提交状态或完成已提交回退。新版本通过启动与真实 DNS 协议探测后才正式提交。
- **显式回退与保留策略**：`rollback` 恢复指定备份，并将被替换的当前配置与数据保存到 `backups/pre-rollback-*` 作为反向回退点。升级成功后按策略清理超量历史备份（运行版本、当前回退点与保留备份引用的版本受保护，默认额外保留最近 2 份备份与 2 个未引用版本）；可使用 `--keep-backups`、`--keep-releases` 与 `--dry-run` 调整或预览。本机备份不能替代异机备份。

## 来源设备的 MAC 建议

在 **系统设置 → 来源设备 → MAC 关联建议** 中选择终端直连的受信任 LAN 接口（默认未开启）。开启查询记录后，可在已备注设备的 IP 旁点击 **查看 MAC** 核对邻居信息并 **确认此 MAC**；后续在同一接口作用域下观察到同一 MAC 的新 IPv4/IPv6 来源时，可在 **待备注来源** 一键确认关联。

- 依赖宿主机 ARP / IPv6 邻居缓存，仅适用于终端直连 LovestDNS 的局域网场景；经路由器 NAT 或代理转发时入口地址为转发设备地址。
- 子网重叠、网关或共享 MAC 会阻止自动确认；静态或陈旧邻居条目仅供查看；IPv6 链路本地地址可继续手工备注。确认后的绑定作为手工绑定保存，且设备在暂时无绑定 IP 时可保留已确认的 MAC。

## 网页配置与外部 API

- **外部 API 开关**：外部 Token 接入默认关闭，可在 **系统设置 → 外部接入** 或主机命令 `sudo lovestdnsctl api on | off | status` 切换，立即生效且持久保存，关闭不影响网页会话登录与主机 `health` 检查。
- **日常配置生效**：在 **解析配置** 与 **域名分流** 中修改参数、域名列表、TTL 规则及高级文件，所有写操作均带并发版本校验（防止多窗口覆盖）与未保存草稿保护：
  - 基础参数、`custom_env.ini`、`unbound_custom.conf` 保存后在 **解析配置 → 配置状态** 执行 **重启 DNS 核心**，任务先确认 Redis 快照再重建核心组件（Web 与登录会话不中断）；若初始化失败自动恢复旧运行配置。
  - `custom_mod.yaml` 支持在 **配置状态** 预览差异后单独应用；域名列表与 TTL 规则根据运行参数自动监听，最终以主动查询结果为准。
  - **系统设置 → 服务信息** 展示持久实例 ID、维护命令、应用提交、前端构建来源、安装收据摘要与独立组件版本声明。

## 开发者从源码构建原生包

在 Linux amd64 构建机准备 Docker、Python 3 venv/pip、Node.js/npm 与 Go 1.27.3：

```sh
python3 scripts/build-integrated-ui.py
python3 -m venv .build/native-tools
.build/native-tools/bin/python scripts/build-components.py --output .build/components-bundle
.build/native-tools/bin/python packaging/components/mosdns_filter.py --output .build/mosdns-filter
.build/native-tools/bin/python scripts/build-native-package.py \
  --components-bundle .build/components-bundle \
  --mosdns-filter .build/mosdns-filter \
  --frontend-dist .build/integrated-web/dist \
  --output .build/lovestdns-native.tar.gz
```

- 打包器依据锁文件校验上游脚本、组件与 MosDNS 过滤扩展，并为 Debian 12（Python 3.11）与 Debian 13（Python 3.13）打入锁定版本离线 wheels，同时生成同名 `.sha256` 与包内 `manifest.json`。详见 [组件构建说明](../packaging/components/README.md) · [DNS 过滤使用说明](dns-filtering.md)。
- 已有核验基础包时，可使用 `scripts/refresh-native-package.py --base <原包> --base-sha256 <可信摘要> --frontend .build/integrated-web/dist --mosdns-filter .build/mosdns-filter --output <新包>` 仅刷新应用与前端（要求工作区干净且前端来自同一提交的 `npm ci` 构建；正式发行可附 `--release`）。
- 仅面向带 `.lovestdns-test-instance` 标记的测试实例，可执行原生端到端验收：`sudo python3 scripts/test-native-instance.py --instance validation`。
