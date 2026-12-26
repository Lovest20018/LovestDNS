# LovestDNS 原生部署

正式版在线安装示例适用于 **Debian 12 / 13、Linux amd64、systemd**。DNS 核心、Web 控制台、指标采集器与维护服务由同一个 systemd 服务管理，运行时无需 Docker。安装包内包含固定上游核心二进制、隔离的 musl 运行库及离线 Python wheels，不覆盖系统 libc，也不依赖 chroot 或容器根文件系统。

## 支持平台与验证进度

当前源码构建的完整包使用 Unbound 1.26.3、DNSCrypt-proxy 2.1.22 官方二进制及 Redis 7.2.17。MosDNS 过滤扩展使用 Go 1.27.5 构建。三个 DNSCrypt 源码补丁只用于可选试验。

| 发行版（amd64） | 系统 Python | 本轮验证范围 |
| --- | --- | --- |
| Debian 12 | 3.11 | v1.0.0 正式版已在独立 systemd 环境验证新装、重启、升级和回退 |
| Debian 13 | 3.13 | v1.0.0 正式版已在独立 systemd 环境验证新装、重启、升级和回退 |
| Ubuntu 22.04 LTS | 3.10 | 单测与官方 Ubuntu Base 中的离线 venv |
| Ubuntu 24.04 LTS | 3.12 | 单测与官方 Ubuntu Base 中的离线 venv |
| Ubuntu 26.04 LTS | 3.14 | 单测与官方 Ubuntu Base 中的离线 venv |

Ubuntu 三个版本仅供实验，均待真实 Ubuntu 主机复验，包括 systemd 启停、升级回退和本机 DNS 共存。安装请使用发行版自带的 `/usr/bin/python3`，系统需提供 systemd、apt-get 和 dpkg-query。完全离线的主机需预装 python3-venv、iproute2、procps、xz-utils、ca-certificates、bash，否则安装器会通过 apt 补齐。离线 wheels 已按 SHA-256 锁定。

## 端口冲突

首次安装前运行 `sudo ss -lntup 'sport = :53'` 查看占用情况。若 systemd-resolved 监听 `127.0.0.53:53`，优先将安装环境文件中的 `DNS_BIND_ADDRESS` 设为主机实际局域网地址，或将 `SUITE_DNS_PORT` 改为可用端口并同步调整客户端。需要监听所有接口时，先确认宿主有独立可用的 DNS 解析路径，再由管理员评估在 resolved 配置中设置 `DNSStubListener=no`。关闭存根后，仍指向该存根的客户端将无法解析。安装器只读检查，不改写 `/etc/resolv.conf`，也不会停止 systemd-resolved。

## 在线安装与离线包入口

**仅用于首次安装正式版。** 已有实例请直接看[升级与回退](#日常维护升级与回退)。升级时省略 `--config` 以保留现有设置。离线环境请使用下方本地安装包方式。

```sh
set -e
curl -fL https://github.com/Lovest20018/LovestDNS/releases/download/v1.0.0/install.py -o install.py
curl -fL https://github.com/Lovest20018/LovestDNS/releases/download/v1.0.0/install.py.sha256 -o install.py.sha256
sha256sum -c install.py.sha256
curl -fL https://raw.githubusercontent.com/Lovest20018/LovestDNS/v1.0.0/.env.native.example -o lovestdns-install.env
chmod 600 lovestdns-install.env
vi lovestdns-install.env
sudo python3 install.py --version 1.0.0 --config ./lovestdns-install.env
sudo lovestdnsctl health
```

根目录 `install.py` 默认选择 `1.0.0`，按精确标签从 GitHub Release 下载 `lovestdns-native-debian-amd64.tar.gz` 及同名 `.sha256`，核对归档、清单和载荷后再执行包内安装器。可通过 `--version` 指定不含 `v` 的其他已发布版本。

仅下载并校验、不执行安装：

```sh
python3 install.py --download-only ./verified-release
```

### 离线安装

从 [v1.0.0 发行页](https://github.com/Lovest20018/LovestDNS/releases/tag/v1.0.0) 下载 `install.py`、`lovestdns-native-debian-amd64.tar.gz` 及各自的 `.sha256`，复制到同一个空目录。首次安装还需带上已编辑的[同版配置样例](https://raw.githubusercontent.com/Lovest20018/LovestDNS/v1.0.0/.env.native.example)，保存为 `lovestdns-install.env`。先确认系统依赖已备齐。

```sh
set -e
sha256sum -c install.py.sha256
sha256sum -c lovestdns-native-debian-amd64.tar.gz.sha256
digest=$(cut -d' ' -f1 lovestdns-native-debian-amd64.tar.gz.sha256)
sudo python3 install.py --package ./lovestdns-native-debian-amd64.tar.gz --sha256 "$digest" --config ./lovestdns-install.env
sudo lovestdnsctl health
```

离线升级已有实例时，去掉命令末尾的 `--config ./lovestdns-install.env`，命名实例还要指定原实例名并使用相应的控制命令。

- `--instance <名称>`：部署独立命名实例（例如 `--instance validation`）。
- `--import-data /path/to/offline-copy`：仅在首次安装且目标数据目录为空时导入已一致化的独立数据副本。
- 安装器不会主动停止宿主机上其他 DNS 或 Docker 服务，也不会直接读取正在运行的旧生产目录。

## 手动解压安装包

也可自行核对 SHA-256 并解压后调用包内安装器：

```sh
sha256sum -c lovestdns-native-debian-amd64.tar.gz.sha256
tar -xzf lovestdns-native-debian-amd64.tar.gz
cd lovestdns-1.0.0
cp native.env.example /root/lovestdns-install.env
chmod 600 /root/lovestdns-install.env
vi /root/lovestdns-install.env
sudo python3 install.py install --config /root/lovestdns-install.env
```

- 默认监听 DNS `0.0.0.0:53/UDP+TCP`、Web `127.0.0.1:8123`。局域网访问请在环境文件中将 `WEB_BIND_ADDRESS` 设为主机内网 IP。
- 新装遇端口占用会安全退出并保留现有服务。首次安装通过 `apt` 补齐 `python3-venv`、`iproute2`、`procps`、`xz-utils`、`ca-certificates`、`bash` 等系统基础包；Python 应用依赖由包内 wheel 离线安装。
- 首次登录使用自动生成的初始管理员密码（首次访问登录页后，默认实例存于 `/var/lib/lovestdns/state/admin-password.initial`），登录后必须修改；勾选“记住登录状态”最多保留 7 天。控制台仅使用管理员 Cookie 会话，写操作校验 CSRF。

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
| `/etc/lovestdns/lovestdns.env` | 受限权限（`0600`）的实例启动参数 |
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

旧版发行附件已下架。升级前备份配置、数据和状态，保留原安装包和本机回退点。回退依靠本机保存的版本与备份。

在 **系统设置 → 软件更新** 点击 **检查更新**，核对更新通道、目标版本与发行说明，确认后启动升级。网页仅提供升级到更新版本的操作：

- 默认跟踪 `Lovest20018/LovestDNS` 最新正式版（`stable` 通道），要求同时存在 amd64 发行包与 `.sha256` 文件；主动切换 `preview` 通道后可在最近 20 条发布记录中检查完整发行版（含预发布版）。
- 更新前绑定已校验摘要，安装由独立 systemd 单元（`lovestdns[-实例名]-update.path` / `-update.service`）在后台执行。升级期间暂停配置与维护写入，重启时 DNS 和控制台会短暂中断。关闭浏览器不影响主机完成升级。
- 版本说明见 [v1.0.0 发行说明](releases/v1.0.0.md) · [已知限制](roadmap.md)。

### 更新通道与专用代理

在同一页的 **更新通道与代理** 区域选择正式版或预览版通道，并配置直连、HTTP CONNECT 或 SOCKS5 代理（仅接受 IPv4/IPv6 地址与端口，可选账号密码）：

- SOCKS5 由代理解析 GitHub 域名，HTTP 使用 CONNECT 并端到端校验目标站点 TLS 证书。
- 该代理仅作用于软件更新检查、校验文件与发行包下载，不影响主机网关、DNS 分流或规则库更新。
- 设置写入 `updates/network.json`（`0600` 权限），页面不回显已保存密码；保留在 `updates` 目录中，不随 `state` 回退被旧配置覆盖。

### 命令行升级与主机维护

```sh
# 在线升级指定版本（默认实例可省略 --instance）
sudo python3 install.py --version 1.0.0 --instance <实例名>

# 常用主机控制命令
sudo lovestdnsctl status
sudo lovestdnsctl health
sudo lovestdnsctl restart
sudo lovestdnsctl logs
sudo lovestdnsctl password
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

## 网页配置

旧实例可以直接升级。安装器读取旧环境文件时忽略 `WEB_UI_TOKEN` 和 `SUITE_READ_TOKEN`，重写时省略两项。回退备份保留原始配置，须按敏感数据保护。旧网关状态文件随状态目录备份，服务不加载其内容。

- **日常配置生效**：在 **解析配置** 与 **域名分流** 中修改参数、域名列表、TTL 规则及高级文件，所有写操作均带并发版本校验（防止多窗口覆盖）与未保存草稿保护：
  - 基础参数、`custom_env.ini`、`unbound_custom.conf` 保存后在 **解析配置 → 配置状态** 执行 **重启 DNS 核心**，任务先确认 Redis 快照再重建核心组件（Web 与登录会话不中断）；若初始化失败自动恢复旧运行配置。
  - `custom_mod.yaml` 支持在 **配置状态** 预览差异后单独应用；域名列表与 TTL 规则根据运行参数自动监听，最终以主动查询结果为准。
  - **系统设置 → 服务信息** 展示持久实例 ID、维护命令、应用提交、前端构建来源、安装收据摘要与独立组件版本声明。

## 原生启动、兼容与监听

- 新版由 `native.bootstrap` 在 systemd 的私有目录生成配置，使用同一个 Python 编译器处理启动及预览的 `custom_mod.yaml`。配置 SERVER_IP 后可用 lovest.dns 和旧别名 paopao.dns。
- 九个受管文件保留已有内容，历史 `force_cn_list.txt` 与 `force_nocn_list.txt` 仍分别并入递归和加密转发列表。四个低层模板 mosdns.yaml、redis.conf、unbound.conf、dnscrypt.toml 仅在数据目录副本与已知旧默认摘要不符时优先读取，并向 bootstrap 日志写兼容提示。不会覆盖用户副本。保留自定义模板时，新默认别名可能不会生效。
- 缓存继续使用 `redis_dns_v2.rdb`，raw 用库 0，forward 用库 1，沿用未显式设置 secret-seed 的旧默认值。自定义模板需自行保持这些设置。
- `native.watcher` 每两秒按 SHA-256 检查活动列表和私有 named.cache。普通列表只重启 MosDNS，开启 TTL 规则后修改该表额外重启 DNSCrypt，根提示单独变动只重启 Unbound raw。写入与重载按维护锁串行执行。
- 离线规则快照来自已核验的 LovestDNS 原生包。种子锁中的 snapshot.version 为历史离线快照的来源标识，无需下载对应旧版本。构建时核对仓库内八个文件的 SHA-256。网址指向更新源，构建仅使用仓库内固定字节。运行期规则更新仍按原有周期和校验策略执行。

## 开发者从源码构建原生包

在 Linux amd64 构建机准备 Docker、Python 3.12 venv/pip、Node.js/npm 与 Go 1.27.5：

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

- 打包器依据锁文件校验离线规则种子、组件与静态 MosDNS 过滤构建，并为上述五个 Python ABI 打入锁定版本离线 wheels，同时生成同名 `.sha256` 与包内 `manifest.json`。详见 [组件构建说明](../packaging/components/README.md) · [DNS 过滤使用说明](dns-filtering.md)。
- 已有同模板、同种子及同组件锁的原生基础包时，可使用 `scripts/refresh-native-package.py --base <原包> --base-sha256 <可信摘要> --frontend .build/integrated-web/dist --mosdns-filter .build/mosdns-filter --output <新包>` 仅刷新应用与前端（要求工作区干净且前端来自同一提交的 `npm ci` 构建；正式发行可附 `--release`）。
- 仅在带 `.lovestdns-test-instance` 标记的隔离测试实例上执行 `sudo python3 scripts/test-native-instance.py --instance validation --require-filter`。开始前关闭过滤并完成首次改密，按提示输入测试管理员密码。保留同目录的 `fixture_session.py` 和 `filter_smoke.py`。脚本会临时切换拦截方式，核对 UDP/TCP 应答，并在过滤测试结束后恢复原设置。
