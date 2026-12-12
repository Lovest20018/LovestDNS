# LovestDNS 集成 API

LovestDNS 提供版本化 `/api/v1/` 集成接口（`meta.api_version=1`），供浏览器控制台与外部运维/观测系统共用同一套配置校验、历史记录、指标采样与受控维护任务机制；旧版 `/api/...` 路径保留兼容。为保持兼容，API 中的 `kind=paopaodns`、诊断报告类型与既有字段语义保持稳定，消费者应忽略未知新增字段。

能力接口中的 `deployment` 字段区分 `native`（Debian 原生 systemd）与 `container`（Docker 集成容器），`dns_defaults` 返回当前部署的默认诊断地址与端口。

## v0.2.8 新增的可选观测字段

- `GET /api/v1/query-records` 的事件可附带 `resolution.route` 和转发耗时 `resolution.upstream_ms`。本地拦截使用已有的 `filter.action`。保留 v1 的 `branch`、`cache_hit` 空值约定。
- `GET /api/v1/query-records/summary` 增加 `p99_ms` 与 `resolution_paths`，每项包含路径、计数和平均转发耗时。没有转发耗时的缓存记录对应 `mean_upstream_ms=null`。详见[查询记录与解析路径](dns-diagnostics.md#查询记录与解析路径)。
- `GET /api/v1/runtime` 的原生实例可返回 `rule_update`。其中 `phase` 表示本轮或最近一次更新状态，`failed_step` 标识失败阶段，`recovery_pending` 表示仍有未完成的规则事务等待处理。没有可用记录时省略该对象。

## 认证与角色

外部 Token 接入默认关闭。管理员可在网页 **系统设置 → 外部接入** 开启或关闭，或在 Debian 原生主机运行 `sudo lovestdnsctl api on | off | status`；设置持久保存并立即生效，无需重启 DNS。

外部接入关闭时，带 Token 的 `/api/v1/...` 与旧 `/api/...` 请求均返回 `HTTP 403 / API_DISABLED`。浏览器管理会话与主机本机 `lovestdnsctl health` 不受该开关影响。

- **管理 Token（`Authorization: Bearer <WEB_UI_TOKEN>`）**：允许读取状态、执行诊断、修改白名单配置与提交受控维护任务。
- **只读 Token（`Authorization: Bearer <SUITE_READ_TOKEN>`）**：仅允许读取实例身份、能力、运行快照、指标及执行 DNS 查询 / 健康检查（未设置时不开放外部只读角色，应与管理 Token 使用不同随机值）。
- **Token 配置位置**：可在 **系统设置 → 外部接入** 查看 API 地址与 OpenAPI 入口；原生实例在 `/etc/lovestdns/lovestdns.env`（命名实例在各自 `.env`）配置并执行 `sudo lovestdnsctl restart` 加载，Docker 版在 Compose `.env` 配置。网页不展示或编辑 Token 值。
- **浏览器管理会话**：独立使用管理员密码与服务端会话（`HttpOnly`、`SameSite=Strict` Cookie + 写操作 CSRF 校验）。勾选“记住登录”最长保留 7 天，否则会话 Cookie 随浏览器关闭失效且服务端最长 12 小时；修改或重设密码立即吊销旧会话。`/auth/*`（含原生网页软件更新与网关联动接口）为控制台内部接口，不向外部 Token 开放。

## 通用约定

除直接返回 OpenAPI 3.1 文档的 `/api/v1/openapi.json` 外，每个响应均包含 `meta.api_version="1"` 与 `meta.request_id`。客户端可提交 `X-Request-ID`（8–64 位 ASCII 字母、数字、下划线或短横线），合法值原样回传，否则由服务端生成。服务端访问日志仅记录角色、路由模板、状态码与耗时，不记录凭据或请求正文。

```json
{
  "data": {},
  "meta": {"api_version": "1", "request_id": "external-check-123"}
}
```

```json
{
  "error": {"code": "INVALID_ARGUMENT", "message": "..."},
  "meta": {"api_version": "1", "request_id": "..."}
}
```

- `HTTP 200` 仅表示接口请求完成，不代表 DNS 解析成功；调用方须同时检查 `data.available`、`data.status`、`data.rcode` 与返回记录。
- 指标均携带来源、单位与采样时间戳；不可比较或采集失败时返回 `null`，不补零。

## 端点索引

| 方法 | 路径 | 只读 Token | 用途 |
| --- | --- | ---: | --- |
| `GET` | `/api/v1/instance` | 是 | 持久实例 ID、版本与部署类型 |
| `GET` | `/api/v1/capabilities` | 是 | 版本、核心来源、权限、记录类型与当前可用能力 |
| `GET` | `/api/v1/runtime` | 是 | 组件状态、两路 Unbound、Redis 与持久化快照 |
| `GET` | `/api/v1/metrics` | 是 | 带来源与单位的 QPS、命中率、Redis 内存指标 |
| `POST` | `/api/v1/dns-test` | 是 | 查询单个域名与指定记录类型 |
| `POST` | `/api/v1/dns-compare` | 是 | 并行对照最多四条明确 DNS 链路 |
| `GET` | `/api/v1/health-check` | 是 | 快速检测内置样本域名 |
| `GET` / `PUT` | `/api/v1/file/{filename}` | 否 | 白名单配置文件读取与条件保存 |
| `GET` | `/api/v1/history/{filename}` | 否 | 查询最多 20 个单文件历史版本 |
| `GET` | `/api/v1/history/{filename}/{revision}` | 否 | 读取指定历史版本内容 |
| `POST` | `/api/v1/history/{filename}/{revision}/restore` | 否 | 校验并恢复单文件指定历史版本 |
| `GET` | `/api/v1/config/state` | 否 | 读取配置应用记录与当前文件比对状态 |
| `GET` | `/api/v1/config/apply-plan` | 否 | 生成配置变更预览与输入指纹 `sha256` |
| `GET` / `POST` | `/api/v1/maintenance/tasks` | 否 | 查询任务列表或提交幂等维护任务 |
| `GET` | `/api/v1/maintenance/tasks/{task_id}` | 否 | 按编号查询任务状态与结果 |
| `GET` | `/api/v1/core-logs/{component}` | 否 | 读取最近 200 行脱敏组件日志 |
| `GET` | `/api/v1/query-records/summary` | 否 | 最近 1 小时 / 24 小时入口统计、采集覆盖与下钻快照 |
| `GET` | `/api/v1/query-records` | 否 | 按时间窗口、游标、设备/IP、域名与响应码筛选记录 |
| `GET` / `PUT` | `/api/v1/source-devices` | 否 | 读取或设置来源 IP 备注（空名称解绑） |
| `GET` / `POST` | `/api/v1/source-devices/groups` | 否 | 管理来源设备、多 IP 绑定与已确认 MAC |
| `GET` | `/api/v1/source-devices/pending` | 否 | 按保留查询分页读取待备注来源 |
| `GET` / `PUT` | `/api/v1/source-devices/mac` | 否 | 读取或保存受信任直连 LAN 接口（Debian 原生） |
| `GET` | `/api/v1/source-devices/mac/evidence?ip={ip}` | 否 | 查询近期来源 IP 的直连邻居 MAC 证据 |
| `GET` | `/api/v1/dns-filter` | 否 | 读取已保存版本、核心活动过滤版本、订阅预览与任务 |
| `GET` | `/api/v1/dns-filter/check` | 否 | 实时查询域名在当前活动过滤规则中的判定 |
| `POST` | `/api/v1/dns-filter/actions` | 否 | 提交过滤规则/订阅/放行维护任务（返回 `202`） |
| `GET` | `/api/v1/openapi.json` | 是 | 获取机器可读 OpenAPI 3.1 契约 |

完整参数与响应结构以运行实例 `/api/v1/openapi.json` 及 [v1 提供方基线](contracts/v1/README.md) 为准。运行 `python scripts/export-api-contract.py --check` 可校验契约与源码一致性。

## 来源设备、查询筛选与 MAC 建议

- **多 IP 设备归属**：设备 ID 隶属本实例，单台设备可绑定多个 IPv4 / IPv6 地址（IPv4 映射 IPv6 自动规范为 IPv4），每个规范化地址仅归属一台设备。转移归属需提交 `previous_device_id`，并发冲突返回 `409`。
- **分页快照一致性**：`query-records` 与 `source-devices/pending` 翻页需复用首次响应的 `end`、`snapshot` 与修订号（`device_revision` / `catalog_revision`）；绑定变化返回 `409`。概览 `group=devices` 按完整来源计数归并后再取前十。
- **MAC 关联建议（Debian 原生）**：默认关闭。管理员通过 `PUT /api/v1/source-devices/mac` 选择受信任直连 LAN 接口后，`mac/evidence` 要求查询采集开启、来源在最近 120 秒出现且可信接口存在近期可达的直连 ARP / IPv6 邻居条目。网关/共享 MAC 返回 `shared_or_gateway`，跨接口重叠返回 `ambiguous_interface`，查询早于邻居更新返回 `query_before_neighbor`。`confirm_mac`、`accept_mac`、`forget_mac` 在持锁重读证据后提交变更，详见 [原生部署 MAC 建议说明](lovestdns-native-deployment.md#来源设备的-mac-建议)。

## 时间、指标与新鲜度语义

- 数值时间戳（`sampled_at`、`created`、`updated`、`saved_at`）为 Unix UTC 秒；`checked_at`、`started_utc` 为带时区 ISO 8601 字符串。
- 采集器目标周期 `interval_seconds=5`，样本新鲜度上限 `max_age_seconds=25`；过期或时钟异常返回 `HTTP 503 / STALE_DATA`，采集器不可连接返回 `503 / UNAVAILABLE`。
- `comparison_reason` 区分 `first_sample`、`process_changed`、`counters_reset`、`missing_counters`、`clock_changed` 与 `comparable`。不可比较时 QPS 与命中率返回 `null`；无查询窗口的真实 QPS 可为 `0`，命中率为 `null`。两路 Unbound 指标不相加冒充客户端总入口流量。

## 配置条件保存与幂等维护任务

- **文件并发版本控制**：读取文件返回磁盘字节 SHA-256 `revision` 与强 `ETag`；写入或历史恢复应提交 `expected_revision` 或 `If-Match: "<revision>"`（新建文件使用 `expected_revision="missing"` 或 `If-None-Match: *`），并发冲突返回 `412 / PRECONDITION_FAILED`。若写盘后历史事务暂不可用返回 `503 / SAVE_UNCONFIRMED`，调用方须重读文件与历史核对后再决定后续操作，切勿盲目重试。
- **维护任务幂等**：应用配置前先读取 `config/apply-plan` 并将 `sha256` 填入 `expected_sha256`（`redis_snapshot` 与 `restart_dns_core` 为 `null`）。正文 `request_id` 为 32 位小写十六进制幂等键（至少保留 7 天，网络重试须复用）。提交返回 `202` 与 `task_id`，通过轮询跟踪 `queued → running → succeeded / failed / interrupted`。
- **原生核心重启**：当 `capabilities.features.restart_dns_core=true` 时，管理员可提交 `action="restart_dns_core"`。任务先确认 Redis 快照再重建 DNS 核心，Web 与采集器保持运行；成功返回 `restarted_unverified`，失败返回 `rollback` 状态。
- **配置应用记录**：`GET /api/v1/config/state` 按当前运行核心进程 PID 与启动时间比对最近成功任务输入，返回 `unknown`、`recorded` 或 `changed`（`verified` 始终为 `false`，最终效果需以实际 DNS 查询验证）。

## 调用示例

```sh
curl -H "Authorization: Bearer $SUITE_READ_TOKEN" \
  -H "X-Request-ID: home-check-0001" \
  http://127.0.0.1:8123/api/v1/metrics

curl -H "Authorization: Bearer $SUITE_READ_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"domain":"example.com","record_type":"A","server":"127.0.0.1","port":53}' \
  http://127.0.0.1:8123/api/v1/dns-test
```

外部平台建议先调用 `instance` 与 `capabilities` 建立清单，再定时拉取 `runtime` / `metrics`，复杂配置编辑可直接深链至控制台 `#/config`、`#/lists`、`#/ttl` 或 `#/advanced`。
