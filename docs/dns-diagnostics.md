# DNS 诊断与宿主机快照

在 **查询与诊断 → DNS 诊断**（以及 **概览** 页的快捷解析测试）中可执行以下诊断操作：

## 页面诊断能力

诊断区支持在 **域名查询 / 链路对照 / 健康检查** 之间切换（切换时自动保留已输入的域名和目标地址，并取消前一次未完成的诊断请求）：

- **域名查询**：查询单个域名的 `A` / `AAAA` / `CNAME` / `NS` / `MX` / `TXT` / `SRV` / `PTR` / `SVCB` / `HTTPS` 记录，返回响应码（RCODE）、解析地址、TTL、耗时、实际传输协议及 PaoPaoDNS Additional 诊断标记。
- **解析链路对照**：并行比较最多四条明确目标（页面默认提供分流入口 `53`、原生递归 `5301`、加密转发 `5304` 三条可编辑预设，可按需修改地址/端口或取消勾选）。
- **健康检查**：快速探测内置样本域名（`www.baidu.com`、`www.google.com`）的 A 记录，需拿到查询名或其 CNAME 链上的有效 IN 目标记录才判定为已解析。
- **导出与导入报告**：下载当前成功诊断的完整 JSON 报告；也可导入 WebUI 导出的报告或宿主机快照脚本生成的 JSON（上限 2 MB，仅在浏览器本地解析，不上传后端且不写入磁盘，界面明确标注为“离线记录”）。

### 探测与结果语义

- 默认使用 UDP 传输，遇到截断标志（TC）时自动回退 TCP 获取完整应答；也可在查询选项中显式指定 TCP。
- 状态区分 `已解析`、`无目标记录`、`DNS 错误`、`应答不完整`、`超时`、`网络错误` 与 `无效应答`。TTL 为 0 仍可正常解析。
- 诊断请求从 **LovestDNS 后端所在网络** 发出，不清空缓存，但可能预热少量查询条目；DNS 成功响应不代表目标网站 TLS 或应用层连接正常。
- 并发容量限制见 [控制面容量边界](control-capacity.md)。

## 宿主机内部统计快照（Docker 可选）

针对 Docker 部署，可在 Linux 宿主机运行只读快照脚本 `scripts/paopaodns-health-snapshot.py`（依赖 Python 3、Docker CLI 与容器内 `dig`），采集 Unbound `stats_noreset` 增量、队列与运行配置指纹，导出 JSON 后导入 WebUI 离线查看：

```sh
python3 scripts/paopaodns-health-snapshot.py \
  --container paopaodns \
  --domain www.qq.com \
  --domain www.google.com \
  --output dns-snapshot.json
```

常用参数示例：

```sh
# 仅探测分流入口，跳过内部端口
python3 scripts/paopaodns-health-snapshot.py \
  --recursive-port 0 --forward-port 0 --output frontend-only.json

# 指定容器内部端口、控制套接字与观察窗口（秒）
python3 scripts/paopaodns-health-snapshot.py \
  --recursive-port 5301 --forward-port 5304 \
  --control-socket /tmp/uc_raw.sock --interval 10 --timeout 6 \
  --output custom-snapshot.json
```

脚本仅执行只读查询，不重置统计计数、不改配置且不重启服务。导出文件包含域名、IP、容器名与端口信息，分享前请自行核对脱敏。

## API 接口说明

外部集成可通过 `/api/v1/dns-test`、`/api/v1/dns-compare` 与 `/api/v1/health-check` 执行同类诊断（支持只读 Token；只读角色默认使用 `capabilities.dns_defaults` 目标，禁止探测任意第三方地址）。完整请求与响应 Schema 见 [集成 API](integration-api.md) 与 [v1 API 契约](contracts/v1/README.md)。
