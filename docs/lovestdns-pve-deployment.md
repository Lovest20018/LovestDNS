# LovestDNS：Docker / PVE CT 兼容部署

本文说明在 **Proxmox VE（Debian CT）或标准 Linux 主机** 上通过源码构建运行 LovestDNS Docker 集成容器的流程。若目标环境为标准 Debian 12 / 13 amd64 且不需要 Docker，优先推荐 [Debian 原生 systemd 部署](lovestdns-native-deployment.md)。

> 当前未发布预构建公共容器镜像，容器版需从本仓库最新源码本地构建。迁移已有数据时，务必先以完整离线副本验证，再切换客户端 DNS。

## 1. 准备 Debian CT（可选，PVE 环境）

推荐起始配置（按实际设备数与缓存体量调整）：

| 项目 | 建议 |
| --- | --- |
| 模板 | Debian 13 amd64（或 Debian 12 amd64） |
| CPU | 2 vCPU |
| 内存 | 4 GiB（为 Redis 快照与镜像构建留出余量） |
| 磁盘 | 至少 20 GiB |
| 网络 | 独立固定内网 IP，桥接到局域网可达网络 |
| 特性 | 非特权 CT，开启 `nesting` 与 `keyctl`（无需特权模式或关闭 AppArmor） |
| 开机启动 | 启用 |

按 [Docker 官方 Debian 安装指南](https://docs.docker.com/engine/install/debian/) 安装 Docker Engine、Buildx 与 Compose 插件，并确认环境与端口无冲突：

```sh
docker version
docker compose version
docker run --rm hello-world
ss -lntup
```

## 2. 准备源码与环境文件

将最新仓库源码拉取到主机（例如 `/opt/lovestdns/source`），准备独立的持久化数据目录与状态目录：

```sh
install -d -m 700 /opt/lovestdns/data /opt/lovestdns/state
cd /opt/lovestdns/source
cp .env.integrated.example .env
chmod 600 .env
openssl rand -hex 32
nano .env
```

将生成的随机值填入 `WEB_UI_TOKEN`，并将示例地址 `192.0.2.60` 替换为实际内网 IP：

```dotenv
PAOPAODNS_SUITE_IMAGE=lovestdns:local
WEB_UI_TOKEN=填入生成的随机值
SUITE_READ_TOKEN=
SUITE_INSTANCE_NAME=LovestDNS
DNS_BIND_ADDRESS=0.0.0.0
DNS_HOST_PORT=53
WEB_BIND_ADDRESS=192.0.2.60
WEB_HOST_PORT=8080
DNS_DATA_DIR=/opt/lovestdns/data
DNS_STATE_DIR=/opt/lovestdns/state
```

- 两个持久目录职责分离：
  - `DNS_DATA_DIR`（容器内 `/data`）：DNS 配置、域名列表、规则库与 Redis RDB。
  - `DNS_STATE_DIR`（容器内 `/var/lib/paopaodns-suite`）：Web 管理员认证、配置历史、实例身份、查询记录、维护任务与日志。
- 网页默认绑定回环地址，局域网访问必须显式设置 `WEB_BIND_ADDRESS`。
- 无需外部只读观测接入时，`SUITE_READ_TOKEN` 留空即可；需要时设置与管理 Token 不同的随机值。外部 Token 接口默认关闭，可在网页 **系统设置 → 外部接入** 开启。

## 3. 迁移旧数据副本（可选）

若从既有 PaoPaoDNS / 旧容器迁移数据：

1. 备份旧实例的完整部署配置、实际环境变量、镜像 digest 及 `/data/custom_env.ini`。
2. 在旧 Redis 执行 `BGSAVE` 并确认持久化完成（`rdb_bgsave_in_progress=0`、`rdb_last_bgsave_status=ok`）。
3. 暂停旧配置写入，将旧 `/data` 完整归档（保留权限与符号链接）后解压到空的 `/opt/lovestdns/data`，并在两端比对校验和。
4. 切勿让两个运行中的 DNS 实例共享同一份可写 `/data`；新实例应始终使用全新的 `DNS_STATE_DIR`。

## 4. 构建并启动容器

在源码根目录依次构建锁定组件、MosDNS 过滤扩展与集成容器镜像：

```sh
docker compose -f docker-compose.integrated.yaml config --quiet
python3 scripts/build-components.py --output .build/components-bundle
python3 packaging/components/mosdns_filter.py --output .build/mosdns-filter
docker compose -f docker-compose.integrated.yaml build
docker compose -f docker-compose.integrated.yaml up -d
docker compose -f docker-compose.integrated.yaml ps
```

首次启动如加载较大 RDB 文件，请观察容器日志等待加载完成，不要反复重建或删除卷。

## 5. 切换前验证

先保持现有局域网 DNS 不变，从客户端直接探测新容器：

```sh
# 将 192.0.2.60 替换为新主机实际 IP
dig @192.0.2.60 example.com A
dig +tcp @192.0.2.60 example.com A
dig @192.0.2.60 example.com AAAA
```

检查容器内 Redis 状态：

```sh
docker compose -f docker-compose.integrated.yaml exec -T paopaodns-suite redis-cli -s /tmp/redis.sock PING
docker compose -f docker-compose.integrated.yaml exec -T paopaodns-suite redis-cli -s /tmp/redis.sock INFO persistence
docker compose -f docker-compose.integrated.yaml exec -T paopaodns-suite redis-cli -s /tmp/redis.sock INFO keyspace
```

查看容器初始化生成的首次管理员密码，打开 `http://<主机内网IP>:8080` 登录并修改初始密码，在控制台核对组件状态、缓存采样新鲜度、主动解析测试与自定义规则生效情况。验证容器重启及宿主机重启自动恢复正常后，再将路由器 DHCP 或终端 DNS 切换至新地址。

> 升级或回退时切勿执行 `docker compose down -v`，否则会删除持久化数据卷。
