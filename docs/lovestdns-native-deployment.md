# LovestDNS 原生部署与运维

正式版在线安装示例适用于 **Debian 12 / 13、Linux amd64、systemd**。DNS 核心、Web 控制台、指标采集器与维护服务由同一个 systemd 服务管理，运行时无需 Docker。安装包内包含固定上游核心二进制、隔离的 musl 运行库及离线 Python wheels，不覆盖系统 libc，也不依赖 chroot 或容器根文件系统。

## 支持平台、系统要求与验证进度

当前源码构建的完整包使用 Unbound 1.26.3、DNSCrypt-proxy 2.1.22 官方二进制及 Redis 7.2.17，MosDNS 过滤扩展使用 Go 1.27.5 构建。三个 DNSCrypt 源码补丁只用于可选试验。

| 发行版（amd64） | 系统 Python | 本轮验证范围 |
| --- | --- | --- |
| Debian 12 | 3.11 | v1.1.1 正式版在独立 systemd 环境验证新装、重启、升级和回退 |
| Debian 13 | 3.13 | v1.1.1 正式版在独立 systemd 环境验证新装、重启、升级和回退 |
| Ubuntu 22.04 LTS | 3.10 | 单测与官方 Ubuntu Base 中的离线 venv |
| Ubuntu 24.04 LTS | 3.12 | 单测与官方 Ubuntu Base 中的离线 venv |
| Ubuntu 26.04 LTS | 3.14 | 单测与官方 Ubuntu Base 中的离线 venv |

- **实验平台说明**：Ubuntu 三个版本仅供实验，均待真实 Ubuntu 主机复验 systemd 启停、升级回退和本机 DNS 共存。当前不提供 ARM 原生包。
- **系统依赖**：安装请使用发行版自带的 `/usr/bin/python3`，系统需提供 `systemd`、`apt-get` 和 `dpkg-query`。完全离线主机需预装 `python3-venv`、`iproute2`、`procps`、`xz-utils`、`ca-certificates`、`bash`，否则在线安装器会通过 `apt` 补齐。Python 应用依赖已按 SHA-256 锁定为离线 wheels。
- **内存与缓存预算**：配置样例默认 `MEMORY_MAX_MB="6144"`、`CACHE_BUDGET_MB="4096"` 仅作为上限。每次启动初始化时，缓存预算会自动按宿主机可用内存与 cgroup 限额缩减（详见[控制面容量边界](control-capacity.md)）。1–2 GB RAM 的小内存主机可直接在环境文件中调低两项参数（最低允许 `MEMORY_MAX_MB="512"`、`CACHE_BUDGET_MB="32"`）。

## 端口冲突

首次安装前运行 `sudo ss -lntup 'sport = :53'` 查看占用情况。若 `systemd-resolved` 监听 `127.0.0.53:53`，优先将安装环境文件中的 `DNS_BIND_ADDRESS` 设为主机实际局域网地址，或将 `SUITE_DNS_PORT` 改为可用端口并同步调整客户端。

需要监听所有接口时，先确认宿主机有独立可用的 DNS 解析路径，再由管理员评估在 resolved 配置中设置 `DNSStubListener=no`（关闭存根后，仍指向该存根的客户端将无法解析）。安装器只做只读检查，不改写 `/etc/resolv.conf`，也不会停止 `systemd-resolved`。

## 在线安装与离线包入口

以下命令用于全新安装。**需要从 PaoPaoDNS 导入数据时，先读[替换步骤](paopaodns-comparison.md#用-lovestdns-替换-paopaodns)，在首次安装时传入 `--import-data`。** 下载前准备空目录，编辑配置样例时将 `DNS_BIND_ADDRESS` 设为本机固定内网地址。

```sh
set -e
curl -fL https://github.com/Lovest20018/LovestDNS/releases/download/v1.1.1/install.py -o install.py
curl -fL https://github.com/Lovest20018/LovestDNS/releases/download/v1.1.1/install.py.sha256 -o install.py.sha256
sha256sum -c install.py.sha256
curl -fL https://raw.githubusercontent.com/Lovest20018/LovestDNS/v1.1.1/.env.native.example -o lovestdns-install.env
chmod 600 lovestdns-install.env
vi lovestdns-install.env
sudo python3 install.py --version 1.1.1 --config ./lovestdns-install.env
sudo lovestdnsctl health
```

根目录在线安装器 `install.py` 默认选择 `1.1.1`，按精确标签从 GitHub Release 下载 `lovestdns-native-debian-amd64.tar.gz` 及同名 `.sha256`，核对归档、清单和载荷后再调用包内安装器。可通过 `--version` 指定不含 `v` 的其他已发布版本。

仅下载并校验、不执行安装：

```sh
python3 install.py --download-only ./verified-release
```

### 离线安装

从 [v1.1.1 发行页](https://github.com/Lovest20018/LovestDNS/releases/tag/v1.1.1) 下载 `install.py`、`lovestdns-native-debian-amd64.tar.gz` 及各自的 `.sha256`，复制到同一个空目录。首次安装还需带上已编辑的[同版配置样例](https://raw.githubusercontent.com/Lovest20018/LovestDNS/v1.1.1/.env.native.example)，保存为 `lovestdns-install.env`。先确认上述系统基础包已备齐。

```sh
set -e
sha256sum -c install.py.sha256
sha256sum -c lovestdns-native-debian-amd64.tar.gz.sha256
digest=$(cut -d' ' -f1 lovestdns-native-debian-amd64.tar.gz.sha256)
sudo python3 install.py --package ./lovestdns-native-debian-amd64.tar.gz --sha256 "$digest" --config ./lovestdns-install.env
sudo lovestdnsctl health
```

根目录 `install.py` 常用参数：

- `--instance <名称>`：部署独立命名实例（例如 `--instance validation`）。
- `--import-data /path/to/offline-copy`：仅在首次安装且目标数据目录为空时导入停写后的独立数据副本。
- 省略 `--config` 时，对已有实例执行原地升级并保留现有主机环境配置。
- 安装器不会主动停止宿主机上其他 DNS 或 Docker 服务，也不会直接读取正在运行的旧生产目录。

## 手动解压安装包

也可自行核对 SHA-256 并解压后调用**包内** `install.py`（注意：包内 `install.py` 需要显式传入 `install` 子命令，与根目录在线安装器参数形式不同）：

```sh
sha256sum -c lovestdns-native-debian-amd64.tar.gz.sha256
tar -xzf lovestdns-native-debian-amd64.tar.gz
cd lovestdns-1.1.1
cp native.env.example /root/lovestdns-install.env
chmod 600 /root/lovestdns-install.env
vi /root/lovestdns-install.env
sudo python3 install.py install --config /root/lovestdns-install.env
```

- 默认监听 DNS `0.0.0.0:53/UDP+TCP`、Web `127.0.0.1:8123`。局域网访问请在环境文件中将 `WEB_BIND_ADDRESS` 设为主机固定内网 IP 并限制访问来源。
- 新装遇端口占用会安全退出并保留现有服务。
- 首次登录使用自动生成的初始管理员密码（首次访问登录页后，默认实例存于 `/var/lib/lovestdns/state/admin-password.initial`），登录后必须修改；勾选“记住登录状态”最多保留 7 天。控制台仅使用管理员 Cookie 会话，写操作校验 CSRF。

### 命名实例与多实例端口

使用**根目录在线安装器**部署命名实例（无需 `install` 子命令）：

```sh
sudo python3 install.py --version 1.1.1 --instance validation --config /path/to/private-test.env
sudo lovestdns-validationctl health
```

若是在**手动解压后的包目录内**调用包内 `install.py`，则传入 `install` 子命令：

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
| `/var/lib/lovestdns/backups` | 升级前一致备份与回退时保留的被替换数据（不含可重建的 `redis_dns_v2.rdb` 缓存快照） |
| `/var/lib/lovestdns/updates` | 网页软件更新任务、专用代理配置、结果与最近 5 份私有安装日志 |

- systemd 仅在服务自身挂载命名空间内将 `/var/lib/lovestdns/data` 映射为 `/data` 并隔离 `/tmp`，不修改宿主机 `/etc/resolv.conf`，Web 也不挂载 Docker socket。
- 网页编辑的 `custom_env.ini` 仅用于 DNS 业务参数与规则变量；原生版禁止其覆盖 `PATH`、Python/动态加载器变量、服务目录、监听端口、`INTERNAL_PORT_BASE` 或 Web 认证等主机保留变量（主机级参数在 `/etc/lovestdns/lovestdns.env` 修改后执行 `sudo lovestdnsctl restart` 生效）。

## 规则数据自动更新

规则库更新与软件版本升级相互独立。环境变量 `UPDATE=daily/weekly/monthly` 控制根提示、GeoIP、BT Tracker 与全局标记数据的更新周期，`UPDATE=no` 关闭自动更新：

- 压缩源文件与根提示保存在 `/data/rule-assets`，解压后的活动文件仍位于 `/data`；用户自定义 Tracker 增补自动保留。
- 每轮下载先完成完整性与格式校验（根提示 MD5、其余三项 SHA-256、XZ 解压大小限制、GeoIP 格式及全局标记内嵌 SHA-512），仅允许白名单内的 HTTPS 上游与 CDN（支持 GitHub 内容 API 回退；配置 SOCKS5 时优先经代理下载，失败自动回退直连）。
- 校验失败保持当前活动规则；替换前获取维护锁并备份活动文件、暂停文件监听、原子替换并重载。加载失败尝试恢复旧文件，不停止 Redis 且不清空缓存。结果保存在 `state/rule-update.json`，可在 **维护 → 组件日志（updater）** 查看详情。

## 主机维护与备份

默认实例通过 `/usr/local/sbin/lovestdnsctl` 管理；命名实例对应 `lovestdns-<名称>ctl`。

### `lovestdnsctl` 常用命令速查

| 命令 | 用途 |
| --- | --- |
| `sudo lovestdnsctl status` | 查看 systemd 服务运行状态 |
| `sudo lovestdnsctl health` | 执行 DNS 与 Web 控制台健康检查（JSON 输出） |
| `sudo lovestdnsctl start` / `stop` / `restart` | 启动、停止或重启实例（启动与重启后自动校验健康状态） |
| `sudo lovestdnsctl logs` | 查看 systemd journal 最近 80 行服务日志 |
| `sudo lovestdnsctl password` | 交互重置控制台管理员密码，并注销现有浏览器会话 |
| `sudo lovestdnsctl upgrade <包路径> --sha256 <摘要>` | 使用已校验的本地原生包原地升级当前实例 |
| `sudo lovestdnsctl rollback` | 回退到最近一次升级前保存的版本与数据快照 |
| `sudo lovestdnsctl templates [status\|diff\|reset]` | 检查、对比或归档恢复沿用的旧版自定义模板 |
| `sudo lovestdnsctl prune --dry-run` | 预览可清理的未引用历史备份和旧版本（去掉 `--dry-run` 执行清理） |

```sh
sudo lovestdnsctl status
sudo lovestdnsctl health
sudo lovestdnsctl logs
sudo lovestdnsctl prune --dry-run
```

### 升级与回退

升级前会自动保存一致的数据与配置快照并记录事务日志；升级若在中途或健康检查阶段失败，会自动尝试回退。

- **网页在线升级**：在控制台 **系统设置 → 软件更新** 检查新版本并触发更新，升级过程由独立 systemd 更新单元执行，页面会自动等待重连并核对结果。
- **命令行在线升级**（保留现有 `/etc/lovestdns/lovestdns.env` 与 `/var/lib/lovestdns/data`）：

  ```sh
  sudo python3 install.py --version <新版本号>
  sudo lovestdnsctl health
  ```

- **命令行离线升级**：下载并校验新版原生包与 `.sha256` 后执行：

  ```sh
  digest=$(cut -d' ' -f1 lovestdns-native-debian-amd64.tar.gz.sha256)
  sudo lovestdnsctl upgrade ./lovestdns-native-debian-amd64.tar.gz --sha256 "$digest"
  sudo lovestdnsctl health
  ```

- **手动主机回退**：若升级后解析行为不符合预期，可执行以下命令恢复到升级前版本与数据快照（被替换的新版数据会保留在 `/var/lib/lovestdns/backups/pre-rollback-*` 中供排查）：

  ```sh
  sudo lovestdnsctl rollback
  sudo lovestdnsctl health
  ```

### 备份与清理策略

从 [v1.0.1-rc.1](releases/v1.0.1-rc.1.md) 起，升级优先保留活动 Redis 缓存。无法硬链接且可用空间不足时，服务会冷启动。新回退点排除 RDB，手动恢复旧备份也忽略其中的 RDB。升级失败自动恢复仍使用原数据目录。导入前请停止原容器写入，数据卷只能包含目录和普通文件。导入会独立复制缓存并收紧权限。

- `sudo lovestdnsctl prune --dry-run` 只预览本机未引用备份和旧版本的清理范围。默认额外保留最近 2 份备份和 2 个未引用版本（可通过 `--keep-backups`、`--keep-releases` 调整），正在运行的版本与当前回退点引用的备份不会被删除。
- 请在数据停止写入或取得一致性快照后，另行备份 `/etc/lovestdns/` 下的配置以及 `/var/lib/lovestdns/` 下的数据和状态。备份可能含有凭据和查询记录，请限制访问权限并另存异机副本。
- 从容器迁移时，还要保留原容器、卷及启动参数。需要恢复原服务时请按[切回 PaoPaoDNS](paopaodns-comparison.md#切回-paopaodns)操作；原生实例的本机回退点无法恢复 Docker 容器。

### 停用与卸载

先将路由器及客户端 DNS 切至其他可用服务器，再停止并清理服务（命名实例请将 `lovestdns` 替换为 `lovestdns-<名称>`）：

```sh
sudo systemctl disable --now lovestdns.service lovestdns-update.path lovestdns-update.service lovestdns-recovery.service 2>/dev/null || true
sudo rm -f /etc/systemd/system/lovestdns.service.d/10-recovery.conf
sudo rmdir --ignore-fail-on-non-empty /etc/systemd/system/lovestdns.service.d 2>/dev/null || true
sudo rm -f /etc/systemd/system/lovestdns.service \
           /etc/systemd/system/lovestdns-recovery.service \
           /etc/systemd/system/lovestdns-update.path \
           /etc/systemd/system/lovestdns-update.service \
           /usr/local/sbin/lovestdnsctl
sudo systemctl daemon-reload
```

确认不再需要保留历史配置、规则和缓存后，再删除程序与数据目录：

```sh
sudo rm -rf /opt/lovestdns /etc/lovestdns /var/lib/lovestdns
```

参见 [v1.1.1 发行说明](releases/v1.1.1.md) 和[已知限制](roadmap.md)。

## 查询记录和转发前检查

[v1.1.0](releases/v1.1.0.md) 新增受管 DNSCrypt 节点清单防回退更新与校验状态展示，并将查询记录主库上限调整为 96 MiB（含 WAL 预算 200 MiB）。请先阅读[回退到小容量版本的注意事项](releases/v1.1.0-rc.3.md)。默认不改变自动转发等待。可在自定义转发设置中选择检查超时后转发，开启前请确认自定义 DNS 可以接收未验证的域名。

## 来源设备的 MAC 建议

[v1.1.0-rc.2](releases/v1.1.0-rc.2.md) 将来源设备分为已备注设备、待备注来源和识别设置。自动观测和局域网反向查询仍需手动开启。请先阅读[设备自动观测与 RouterOS 配置](source-observations.md)，了解采集、保留和清除方式。

在 **系统设置 → 来源设备 → 识别设置 → MAC 关联建议** 中选择终端直连的受信任 LAN 接口（默认未开启）。开启查询记录后，在 **已备注设备** 中展开 **管理**，点击 IP 旁的 **查看 MAC** 核对邻居信息并 **确认此 MAC**；后续在同一接口作用域下观察到同一 MAC 的新 IPv4/IPv6 来源时，可在 **待备注来源** 一键确认关联。

- 依赖宿主机 ARP / IPv6 邻居缓存，仅适用于终端直连 LovestDNS 的局域网场景；经路由器 NAT 或代理转发时入口地址为转发设备地址。
- 子网重叠、网关或共享 MAC 会阻止自动确认；静态或陈旧邻居条目仅供查看；IPv6 链路本地地址可继续手工备注。确认后的绑定作为手工绑定保存，且设备在暂时无绑定 IP 时可保留已确认的 MAC。

## 网页配置

- **日常配置生效**：在 **解析配置** 与 **域名分流** 中修改参数、域名列表、TTL 规则及高级文件，所有写操作均带并发版本校验（防止多窗口覆盖）与未保存草稿保护：
  - 基础参数、`custom_env.ini`、`unbound_custom.conf` 保存后在 **解析配置 → 配置状态与应用** 执行 **重启 DNS 核心**，任务先确认 Redis 快照再重建核心组件（Web 与登录会话不中断）；若初始化失败自动恢复旧运行配置。
  - `custom_mod.yaml` 支持在 **配置状态与应用** 预览差异后单独应用；域名列表与 TTL 规则根据运行参数自动监听，最终以主动查询结果为准。
  - **系统设置 → 服务信息** 展示持久实例 ID、维护命令、应用提交、前端构建来源、安装收据摘要与独立组件版本声明。

## 原生启动、兼容与监听

- 新版由 `native.bootstrap` 在 systemd 的私有目录生成配置，使用同一个 Python 编译器处理启动及预览的 `custom_mod.yaml`。配置 `SERVER_IP` 后可用 `lovest.dns` 和旧别名 `paopao.dns`。
- 九个受管文件保留已有内容，历史 `force_cn_list.txt` 与 `force_nocn_list.txt` 仍分别并入递归和加密转发列表。四个低层模板 `mosdns.yaml`、`redis.conf`、`unbound.conf`、`dnscrypt.toml` 仅在数据目录副本与已知旧默认摘要不符时优先读取，并向 bootstrap 日志写兼容提示，不会覆盖用户副本。保留自定义模板时，新默认别名可能不会生效。
- 缓存继续使用 `redis_dns_v2.rdb`，raw 用库 0，forward 用库 1，沿用未显式设置 `secret-seed` 的旧默认值。自定义模板需自行保持这些设置。
- `native.watcher` 每两秒按 SHA-256 检查活动列表和私有 `named.cache`。普通列表只重启 MosDNS，开启 TTL 规则后修改该表额外重启 DNSCrypt，根提示单独变动只重启 Unbound raw。写入与重载按维护锁串行执行。
- 离线规则快照来自已核验的 LovestDNS 原生包。种子锁中的 `snapshot.version` 为历史离线快照的来源标识，无需下载对应旧版本。构建时核对仓库内八个文件的 SHA-256；网址指向更新源，构建仅使用仓库内固定字节。运行期规则更新仍按原有周期和校验策略执行。

> 需要从源码自行编译组件并打包原生安装包时，请查阅 [开发、构建与原生打包说明](../integrated/README.md#从源码构建原生包)。
