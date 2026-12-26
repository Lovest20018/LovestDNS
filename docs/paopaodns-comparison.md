# LovestDNS 与上游 PaoPaoDNS 的区别

本文对照 [kkkgo/PaoPaoDNS 的 `a8da2e6`](https://github.com/kkkgo/PaoPaoDNS/tree/a8da2e62a73026c9594b7edc36447538e51000ee) 与 LovestDNS `v1.0.0` 的源码和默认配置。

已有 Docker 或 Compose 环境、需要 ARM 镜像，或只想为其他服务提供递归 DNS，可以直接用 **PaoPaoDNS**。使用 amd64 主机，希望在网页里查某台设备的请求、处理误拦截、恢复旧配置，可以选 **LovestDNS**。

LovestDNS 独立维护源码、版本和发行包。它自带 DNS 核心，安装后会独立监听 DNS 端口，不能直接接管正在运行的 PaoPaoDNS 容器。

## 哪些能力沿用上游

- **两种解析模式**。`CNAUTO=no` 时由 Unbound 直接递归。`CNAUTO=yes` 时由 MosDNS 接收请求，按域名列表、CN 标记和 IP 判断选择递归、加密转发或自定义转发。
- **分流与规则**。强制递归、强制 DNSCrypt、指定转发、IPv6 策略、TTL 规则和定期更新规则库都是[上游已有的能力](https://github.com/kkkgo/PaoPaoDNS/blob/a8da2e62a73026c9594b7edc36447538e51000ee/README.md)。LovestDNS 为这些配置提供网页编辑、应用状态和历史版本。
- **缓存布局**。两者都用 `redis_dns_v2.rdb` 持久化缓存。默认递归实例使用 Redis 库 0，转发实例使用库 1。使用自定义模板时应核对库号和缓存参数。

## 日常操作有什么变化

| 任务 | PaoPaoDNS | LovestDNS |
| --- | --- | --- |
| 启动和部署 | 用 Docker 或 Compose 运行多架构镜像，挂载 `/data`，由容器脚本启动组件 | 用原生包安装 systemd 服务，由 Python 生成配置、启动组件并监听规则变化。支持命名实例和 `lovestdnsctl` |
| 修改配置 | 设置容器环境变量或编辑挂载文件，脚本监听列表变化 | 网页校验版本、保留历史并支持恢复。列表按启用状态自动重载，`custom_mod.yaml` 可预览后应用。基础参数、`custom_env.ini` 和 `unbound_custom.conf` 保存后需重启 DNS 核心 |
| 排查解析异常 | 查看日志，用 `test.sh`、`debug.sh` 或 `ADDINFO` 追踪查询 | 按设备、域名和响应码筛选，可查看分流触发条件、最终采用的应答路径和失败原因，也可对照多条链路的 UDP/TCP 结果 |
| 处理误拦截 | 检查自定义规则、Hosts 或指定记录 | 过滤扩展支持订阅预览、拦截和白名单规则、命中原文追踪，以及按域名临时或永久放行 |
| 检查缓存 | 通过组件和缓存文件检查运行情况 | 分别展示 MosDNS 内存命中、两路 Unbound 统计、Redis 内存和快照状态。受管 Redis 模板可用 `REDIS_MAXMEMORY_MB` 单独指定上限 |
| 更新软件 | 拉取新镜像并重建容器，保留挂载数据 | 网页或命令行升级原生包，升级前备份，失败时尝试回退。软件升级与 `UPDATE` 控制的规则库更新相互独立 |

**查询记录和广告过滤默认都关闭**，可以分别启用。查询记录最多保留 24 小时或 10 万条，先达到的限制生效。只有支持观测的 MosDNS 入口才能提供逐条路径证据。单条请求是否命中下游 Unbound 或 Redis 仍可能未知，各层命中率也不能相加。详见[查询与缓存诊断](dns-diagnostics.md)。

## 同一条查询可能有什么不同

以下行为以默认模板为准，导入的自定义模板可能保留旧行为。

| 场景 | PaoPaoDNS | LovestDNS |
| --- | --- | --- |
| 反查内网地址，例如 `192.168.1.8` 的 PTR | Unbound 设置 `unblock-lan-zones: yes`。MosDNS 在非 A/AAAA 分支未取得目标记录时会继续尝试转发 | Unbound 启用内置私有反查区。该分支遇到本地 `NXDOMAIN` 或模板列出的私有反查域时停止二次转发。需要自建内网反查时，在 `unbound_custom.conf` 中配置对应区域 |
| 设置有效的 `SERVER_IP` | `paopao.dns` 指向该地址 | 保留 `paopao.dns`，增加 `lovest.dns`。默认服务器名改为 `LovestDNS` |
| 启用 LovestDNS 广告过滤并命中拦截规则 | 按上游配置的规则处理 | 分流模式下在 MosDNS 查缓存前直接应答，可选空 IP、`NXDOMAIN` 或 `REFUSED`。纯递归模式绕过此过滤扩展 |

例如，看到一条 `NXDOMAIN` 时，可以先查当次请求的过滤判定。域名本身不存在也会得到该响应码，单凭响应码无法确认拦截。操作见[过滤与放行](dns-filtering.md)。

## 用 LovestDNS 替换 PaoPaoDNS

**只想换服务、无需保留旧规则和缓存？** 按[首次安装](../README.md#首次安装到-debian)部署到新地址，然后直接执行下方的[验证和切换](#验证和切换)。需要保留原数据时，先完成下列准备。

### 迁移前检查

1. **确认平台和端口。** v1.0.0 正式包面向 Debian 12/13 amd64。Ubuntu 22.04/24.04/26.04 LTS 仅供实验，待实机验证。原生实例默认监听 `0.0.0.0:53`（UDP/TCP），控制台默认监听 `127.0.0.1:8123`。与原容器并行验证时，先在[实例环境文件](../.env.native.example)中调整 `DNS_BIND_ADDRESS` 或 `SUITE_DNS_PORT`，避免争用端口。
2. **核对依赖内部端口的设备。** 若网关原来直连容器的转发缓存端口 `5304`，原生实例默认只在回环地址提供该服务。需要局域网访问时核对 `FORWARD_BIND_ADDRESS`。修改 `INTERNAL_PORT_BASE` 后，转发端口随之变为基准值加 3。
3. **分开迁移文件和环境变量。** 首次安装且目标数据目录为空时，可用 `--import-data` 导入原 `/data` 的一致离线副本。默认实例将数据保存在 `/var/lib/lovestdns/data`。另行核对 Compose 或 `docker run` 中传入的变量，主机监听与资源参数写入 `/etc/lovestdns/lovestdns.env`。
4. **检查旧模板和实际应答。** 已知旧默认模板会使用随包版本，改过的 `mosdns.yaml`、`unbound.conf`、`redis.conf` 和 `dnscrypt.toml` 会优先沿用用户副本。先检查兼容提示，再测试常用域名、指定转发和内网 PTR，确认后再切换客户端。

### 准备独立数据副本

优先选用另一台 Debian 主机，先让原容器继续为其他设备提供服务。记录原容器名称、镜像版本、启动参数、挂载和路由器下发的 DNS 地址。保留原卷和 Compose 文件。复制期间原容器要短暂停机，请先安排可用的备用 DNS。

下面的命令在原 Docker 主机执行。把 `paopaodns` 改为实际容器名。示例使用新建的私有目录，复制的是 `/data` 下的内容，包括隐藏文件。复制失败时也会尝试启动原容器，失败的副本不能用于安装。

```sh
set -e
container=paopaodns
snapshot=$(mktemp -d)
mkdir "$snapshot/data"
sudo docker stop --time 60 "$container"
if ! sudo docker cp "$container:/data/." "$snapshot/data/"; then
  sudo docker start "$container"
  exit 1
fi
sudo docker start "$container"
printf '数据副本位于 %s/data\n' "$snapshot"
sudo du -sh "$snapshot/data"
```

确认原容器恢复应答，再将副本通过受保护的方式传到新主机。下例假定副本位于 `/srv/paopaodns-copy/data`，该目录下应直接放置原规则及缓存文件。检查自定义模板和符号链接，避免引用原容器专用路径。副本生成后若修改原规则，切换前需核对并补齐这些改动。

### 首次安装并导入

在新主机空目录执行。编辑环境文件时，将 `DNS_BIND_ADDRESS` 设为本机固定内网地址。对照旧配置核实 `CNAUTO`、`IPV6`、`UPDATE`、自定义上游及资源限制。不要把整份 Compose 文件当作安装环境文件。

```sh
set -e
base=https://github.com/Lovest20018/LovestDNS/releases/download/v1.0.0
curl -fL "$base/install.py" -o install.py
curl -fL "$base/install.py.sha256" -o install.py.sha256
sha256sum -c install.py.sha256
curl -fL https://raw.githubusercontent.com/Lovest20018/LovestDNS/v1.0.0/.env.native.example -o lovestdns-install.env
chmod 600 lovestdns-install.env
vi lovestdns-install.env
sudo python3 install.py --version 1.0.0 --config ./lovestdns-install.env \
  --import-data /srv/paopaodns-copy/data
sudo lovestdnsctl health
```

同机试运行时，如旧容器已占用 53，请在安装前把 `SUITE_DNS_PORT` 临时改为 `15353`。分流模式还需检查 `5301–5304`，冲突时将 `INTERNAL_PORT_BASE` 设为另一组连续四个空闲端口的起始值。控制台默认监听本机 `8123`，参见[登录方法](../README.md#首次安装到-debian)。

### 验证和切换

从一台测试设备执行下列命令，将示例地址和端口换成实际值。`dig` 在 Debian 的 `dnsutils` 包中提供。

```sh
server=192.0.2.53
port=53
dig @"$server" -p "$port" www.baidu.com A
dig @"$server" -p "$port" www.baidu.com A +tcp
dig @"$server" -p "$port" www.example.org AAAA
```

- 确认 UDP 和 TCP 均有应答。再用自己的内网域名、指定转发域名、强制递归列表和 `dig -x` 反查做对照。结合 IPv6 和过滤策略判断应答，公网 CDN 地址可能不同。
- 在控制台核对模板兼容提示和分流规则。按需打开查询记录，用一台测试设备复现请求。若入口为纯递归模式，MosDNS 的分流和广告过滤不会生效。
- **另一台主机**可先只改一台设备的 DNS。验证通过后，再改路由器的 DHCP、IPv6 DNS 通告和静态配置，确认设备已使用新地址。
- **同机复用 53 端口**时，先阻止旧容器随主机自动启动并记录原策略，停止原容器。将 `/etc/lovestdns/lovestdns.env` 中的 `SUITE_DNS_PORT` 改回 `53`，运行 `sudo lovestdnsctl restart` 和 `sudo lovestdnsctl health`，再用 53 端口复测。普通客户端通过 DHCP 获取 DNS 地址时不能指定 `15353`。

### 切回 PaoPaoDNS

若解析结果不符合预期，保留新实例数据用于排查。两台主机并行运行时，确认原服务正常后，把路由器和设备的 DNS 改回原地址。若同机共用端口，先执行 `sudo systemctl disable --now lovestdns.service` 释放端口并防止重启后抢占，再用原卷和启动参数启动原容器，恢复原自启策略。用同一组 UDP、TCP、内网正反查用例复测。不要把新服务写过的数据覆盖回原卷。

## 源码对照

- 上游的 [Dockerfile](https://github.com/kkkgo/PaoPaoDNS/blob/a8da2e62a73026c9594b7edc36447538e51000ee/Dockerfile) 和 [启动脚本、解析模板](https://github.com/kkkgo/PaoPaoDNS/tree/a8da2e62a73026c9594b7edc36447538e51000ee/src)。
- LovestDNS 的[原生运行时](../packaging/native/runtime/)、[默认模板](../packaging/templates/)和[旧模板识别逻辑](../integrated/runtime/template_diagnostics.py)。原生包按[组件清单](../packaging/components.lock.json)和 [MosDNS 源码锁](../packaging/mosdns-filter.lock.json)独立构建，无需提取上游镜像。
