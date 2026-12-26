# LovestDNS

**给家庭和小型局域网用的 DNS 服务器，自带中文 Web 控制台。**

LovestDNS 在本机做递归解析和缓存，也能按域名选择加密转发或指定上游。遇到网页打不开、设备频繁请求某个域名，或广告过滤误拦截时，可以从控制台查到具体请求，再决定要改哪条规则。

[下载 v1.0.0](https://github.com/Lovest20018/LovestDNS/releases/tag/v1.0.0) · [部署指南](docs/lovestdns-native-deployment.md) · [发行说明](docs/releases/v1.0.0.md) · [与 PaoPaoDNS 的区别](docs/paopaodns-comparison.md) · [全部文档](docs/README.md)

> **v1.0.0 正式版** 适用于 Debian 12 / 13 amd64，使用 systemd 管理，安装和运行无需 Docker。

**准备新装？** 直接看[首次安装](#首次安装到-debian)或[离线安装](docs/lovestdns-native-deployment.md#离线安装)。

**正在用 PaoPaoDNS？** 先看[两者的区别](#与-paopaodns-的区别)，再按[迁移步骤](docs/paopaodns-comparison.md#用-lovestdns-替换-paopaodns)准备数据和切换客户端。

## 与 PaoPaoDNS 的区别

两者都支持 Unbound 递归、Redis 持久化缓存、DNSCrypt 加密转发和按域名分流。主要差别在部署方式、日常管理和排查问题的手段。

| 使用场景 | PaoPaoDNS | LovestDNS v1.0.0 |
| --- | --- | --- |
| 部署 | Docker 或 Compose，多架构镜像，挂载 `/data` | Debian amd64 原生包，systemd 服务，自带中文 Web 控制台 |
| 改分流规则 | 修改容器变量、列表和配置文件 | 在网页编辑、校验并查看生效状态，可比较和恢复历史配置 |
| 查一台设备为什么打不开网站 | 查看组件日志和调试标记 | 按设备、域名、耗时筛选请求，查看有记录的解析路径，主动对照不同上游 |
| 处理误拦截 | 排查 Hosts 和自定义规则 | 预览过滤订阅、查看命中原文，临时或永久放行 |
| 内网反查 | 私网反查未命中时可能继续转发 | 默认保留私有反查区，已有内网 PTR 服务时需核对转发配置 |

依赖 ARM 镜像或现有容器编排时，可继续使用 PaoPaoDNS。完整对照见[默认解析行为、端口和模板兼容性](docs/paopaodns-comparison.md)。

## 先看你想解决什么问题

| 遇到的情况 | 从哪里开始 |
| --- | --- |
| 手机能打开网站，电视却不行 | 先在「查询与诊断」开启记录并复现问题，再按来源设备和域名筛选，对照响应码、耗时和实际采用的解析路径。 |
| 开启过滤后，某个应用不能登录 | 在「广告过滤」查看命中的订阅和规则原文。临时放行对本实例全部设备生效。等客户端缓存过期后复测。 |
| 内网域名要交给指定服务器 | 在「域名分流」设置转发目标和域名列表，再用主动查询核对应答。 |
| 想知道为什么偶尔很慢 | 在「概览」打开耗时至少 1 秒的查询，对照缓存、递归和转发记录。 |
| 改完配置后出现异常 | 在「维护」比较配置版本，按需恢复。重要配置另做异机备份。 |

查询记录和广告过滤默认关闭。开启查询记录后，最多保留 24 小时或 10 万条，以先达到者为准。经路由器转发时，看到的来源可能只有路由器。缺少路径证据时，控制台会显示未知。

## 选择解析模式

- **分流模式**（默认 `CNAUTO=yes`）由 MosDNS 接收请求，按规则选择 Unbound 递归、DNSCrypt 加密转发或指定服务器。可启用广告过滤，命中时直接应答。
- **纯递归模式**（`CNAUTO=no`）由 Unbound 直接应答，适合给其他 DNS 服务做上游。此模式绕过 MosDNS 分流和广告过滤。

两种模式都支持 Redis 持久化缓存。详见[查询路径与缓存指标](docs/dns-diagnostics.md)和[过滤规则与放行](docs/dns-filtering.md)。

## 替换正在运行的 PaoPaoDNS

LovestDNS 自带 DNS 核心，会独立监听端口。**如需导入原来的数据，请在首次安装前准备好副本。** 安装完成后再加 `--import-data` 无法补做导入。

1. **保留原服务。** 记录容器端口、环境变量和挂载位置。暂停写入后复制完整的 `/data`，保留原容器和原卷。两套服务不要共用可写目录。
2. **单独试运行。** 优先用另一台主机或独立地址。同机试运行可暂用 `15353`，同时检查内部端口。按[迁移指南](docs/paopaodns-comparison.md#用-lovestdns-替换-paopaodns)安装并导入副本，另行核对 Compose 环境变量。
3. **验证后切换。** 测试 UDP、TCP、内网域名、PTR 和指定转发。确认新服务在目标地址的 53 端口可用，再改路由器或客户端 DNS。发现异常时切回原容器。

## 首次安装到 Debian

推荐使用 **Debian 12 / 13、amd64、systemd**。运行时无需 Docker。Ubuntu 22.04 / 24.04 / 26.04 LTS 仍处于实验阶段，尚待实机验证，详见[平台说明](docs/lovestdns-native-deployment.md)。当前不提供 ARM 原生包。

**1. 确认监听地址。** 安装前检查 53 端口。极简系统缺少 `ss` 时先安装 `iproute2`。默认 DNS 监听所有 IPv4 接口，控制台只监听本机。建议将 DNS 绑定到主机的局域网地址，并限制访问来源。

```sh
sudo ss -lntup 'sport = :53'
```

若端口已占用，先查看[端口冲突处理](docs/lovestdns-native-deployment.md#端口冲突)。已有 PaoPaoDNS 容器时，先停写并取得一致的离线数据副本。仅在首次安装且目标目录为空时，使用 `--import-data` 导入副本。详见[迁移清单](docs/paopaodns-comparison.md)。

**2. 下载安装器和同版本配置样例。** 在空目录下载，使用文本编辑器将 `DNS_BIND_ADDRESS` 改成服务器的固定内网地址。控制台使用 HTTP，建议保留 `WEB_BIND_ADDRESS="127.0.0.1"`，通过 SSH 转发访问。

```sh
set -e
curl -fL https://github.com/Lovest20018/LovestDNS/releases/download/v1.0.0/install.py -o install.py
curl -fL https://github.com/Lovest20018/LovestDNS/releases/download/v1.0.0/install.py.sha256 -o install.py.sha256
sha256sum -c install.py.sha256
curl -fL https://raw.githubusercontent.com/Lovest20018/LovestDNS/v1.0.0/.env.native.example -o lovestdns-install.env
chmod 600 lovestdns-install.env
vi lovestdns-install.env
```

**3. 安装并验证。** 安装器下载原生包并核对 SHA-256 和包内清单。需要离线安装或多实例部署时，参阅[部署指南](docs/lovestdns-native-deployment.md)。

```sh
sudo python3 install.py --version 1.0.0 --config ./lovestdns-install.env
sudo lovestdnsctl health
```

**4. 打开控制台。** 无桌面服务器可在自己的电脑上执行 `ssh -N -L 8123:127.0.0.1:8123 用户名@服务器地址`，保持连接并在本机浏览器打开 `http://127.0.0.1:8123`。如需直接监听内网，请把 `WEB_BIND_ADDRESS` 绑定到固定内网 IP，并限制访问来源。

首次打开登录页后，默认实例的初始密码保存在服务器的 `/var/lib/lovestdns/state/admin-password.initial`，登录后按提示修改。也可在服务器运行 `sudo lovestdnsctl password` 交互设置新密码，此操作会注销已有会话。

先把一台设备的 DNS 设为服务器的局域网地址，访问常用网站并验证内网域名。确认解析正常后，再通过路由器将 DNS 地址下发给其他设备。

## 日常维护

- 规则库更新周期由 `UPDATE` 控制。广告过滤订阅可先预览，确认规则后再应用。
- 在「维护」中核对配置历史。请另行备份配置、数据和状态目录，详见[主机维护与备份](docs/lovestdns-native-deployment.md#主机维护与备份)。

## 项目与许可

LovestDNS 是独立维护的开源项目，源自 [PaoPaoDNS](https://github.com/kkkgo/PaoPaoDNS)，保留其递归、缓存和分流设计，独立构建原生服务、Web 控制台及 MosDNS 过滤扩展。项目采用 [GNU GPLv3](LICENSE)。组件版本和来源见[构建说明](packaging/components/README.md)与[第三方许可声明](packaging/components/THIRD-PARTY.md)。

[源码结构](docs/project-layout.md) · [开发与测试](integrated/README.md) · [验证范围](docs/verification.md) · [已知限制](docs/roadmap.md)
