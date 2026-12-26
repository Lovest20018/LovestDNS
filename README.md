# LovestDNS

**给家庭和小型局域网用的 DNS 服务器，自带中文 Web 控制台。**

LovestDNS 在本机做递归解析和缓存，也能按域名选择加密转发或指定上游。遇到网页打不开、设备频繁请求某个域名，或广告过滤误拦截时，可以从控制台查到具体请求，再决定要改哪条规则。

[下载 v1.0.0](https://github.com/Lovest20018/LovestDNS/releases/tag/v1.0.0) · [安装与回退](docs/lovestdns-native-deployment.md) · [发行说明](docs/releases/v1.0.0.md) · [与 PaoPaoDNS 的区别](docs/paopaodns-comparison.md) · [全部文档](docs/README.md)

> **v1.0.0 正式版** 适用于 Debian 12 / 13 amd64，安装和运行无需 Docker。已有实例请先备份，再按下方升级步骤操作，不要用示例配置覆盖原设置。

**快速入口**　[首次安装](#首次安装到-debian) · [已有实例升级](#已有原生实例升级) · [离线安装](docs/lovestdns-native-deployment.md#离线安装) · [迁移容器数据](docs/paopaodns-comparison.md)

## 先看你想解决什么问题

| 遇到的情况 | 从哪里开始 |
| --- | --- |
| 手机能打开网站，电视却不行 | 先在「查询与诊断」开启记录并复现问题，再按来源设备和域名筛选，对照响应码、耗时和实际采用的解析路径。 |
| 开启过滤后，某个应用不能登录 | 在「广告过滤」查看命中的订阅和规则原文。临时放行对本实例全部设备生效。等客户端缓存过期后复测。 |
| 内网域名要交给指定服务器 | 在「域名分流」设置转发目标和域名列表，再用主动查询核对应答。 |
| 想知道为什么偶尔很慢 | 在「概览」打开耗时至少 1 秒的查询，对照缓存、递归和转发记录。 |
| 改完配置后出现异常 | 在「维护」比较配置版本，按需恢复。升级前另做完整备份，保留原安装包。 |

查询记录和广告过滤默认关闭。开启查询记录后，最多保留 24 小时或 10 万条，以先达到者为准。经路由器转发时，看到的来源可能只有路由器。缺少路径证据时，控制台会显示未知。

## 选择解析模式

- **分流模式**（默认 `CNAUTO=yes`）由 MosDNS 接收请求，按规则选择 Unbound 递归、DNSCrypt 加密转发或指定服务器。可启用广告过滤，命中时直接应答。
- **纯递归模式**（`CNAUTO=no`）由 Unbound 直接应答，适合给其他 DNS 服务做上游。此模式绕过 MosDNS 分流和广告过滤。

两种模式都支持 Redis 持久化缓存。详见[查询路径与缓存指标](docs/dns-diagnostics.md)和[过滤规则与放行](docs/dns-filtering.md)。

## 已有原生实例升级

旧版本已从 GitHub Releases 下架。升级前请备份配置、数据和状态目录，保留原安装包和本机回退点。优先在「系统设置 → 软件更新」选择正式版。已运行相同或更新版本时，请勿重复执行以下升级命令。

从旧版升级到 v1.0.0 时，可在空目录执行以下命令。**不要传入首次安装的样例配置**，`--config` 会覆盖同名设置。命名实例请在安装命令末尾加上原来的 `--instance 实例名`，并用对应的 `lovestdns-实例名ctl` 检查健康。

```sh
set -e
curl -fL https://github.com/Lovest20018/LovestDNS/releases/download/v1.0.0/install.py -o install.py
curl -fL https://github.com/Lovest20018/LovestDNS/releases/download/v1.0.0/install.py.sha256 -o install.py.sha256
sha256sum -c install.py.sha256
sudo python3 install.py --version 1.0.0
sudo lovestdnsctl health
```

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

## 更新和维护

- **软件升级**在「系统设置 → 软件更新」中确认。升级会短暂重启 DNS 和网页，失败时尝试回退。软件更新代理仅用于检查和下载软件。
- **规则库更新**由 `UPDATE` 单独控制。广告订阅支持预览和复核，应用前可查看不支持的规则。
- **备份与恢复**请保留异机副本。主机上的配置历史、Redis 快照和版本回退点分别用于不同场景，详见[日常维护](docs/lovestdns-native-deployment.md#日常维护升级与回退)。

## 项目与许可

LovestDNS 是独立维护的开源项目，源自 [PaoPaoDNS](https://github.com/kkkgo/PaoPaoDNS)，保留其递归、缓存和分流设计，独立构建原生服务、Web 控制台及 MosDNS 过滤扩展。项目采用 [GNU GPLv3](LICENSE)。组件版本和来源见[构建说明](packaging/components/README.md)与[第三方许可声明](packaging/components/THIRD-PARTY.md)。

[源码结构](docs/project-layout.md) · [开发与测试](integrated/README.md) · [验证范围](docs/verification.md) · [已知限制](docs/roadmap.md)
