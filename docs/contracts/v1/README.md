# LovestDNS API v1 提供方基线

当前提供方基线对应正式版 `0.2.7`，API 主版本为 `1`。外部 Token 接入默认关闭；浏览器管理会话使用独立认证，软件更新与网关联动接口仅开放给浏览器管理员会话。[集成 API 说明](../../integration-api.md) · [v0.2.7 发行说明](../../releases/v0.2.7.md)

## 基线文件说明

- `openapi.json`：由真实 `/api/v1/openapi.json` 处理函数导出的 OpenAPI 3.1 规范。
- `samples.json`：由真实 Flask 测试客户端生成的确定性脱敏请求/响应样例，覆盖管理员与只读角色权限边界、指标新鲜度、条件保存冲突、DNS 诊断、查询记录、来源设备、DNS 过滤与网关联动边界。
- `manifest.json`：记录软件与 API 版本、确定性源码哈希摘要（`source.sha256`）及导出产物摘要。

查询最近更新该基线的 Git 提交：

```sh
git log -1 --format=%H -- docs/contracts/v1/manifest.json
```

## 样例来源与确定性保证

所有样例均经由真实 Flask 路由、鉴权、参数校验、业务处理函数与响应封装产生（`provenance.response=real_flask_handler`、`scenario=synthetic_test`），不包含任何真实主机数据或凭据。导出过程仅替换 I/O 与时钟边界（临时目录、固定公开 UUID、固定 Unix UTC 时间 `1792972800` 与合成采集/DNS 报文），不联网且不读取宿主机状态，重复导出逐字一致。

## 校验与重新导出

使用已安装 `Flask`、`PyYAML`、`pytest` 与 `jsonschema` 的 Python 3.11+ 环境，在仓库根目录执行：

```sh
python -m pip install -r web/backend/requirements.txt -r integrated/tests/requirements.txt
python scripts/export-api-contract.py --check
python -m pytest integrated/tests scripts/tests -q -p no:cacheprovider
python -m pytest web/backend/tests -q -p no:cacheprovider
python scripts/freeze-standalone.py
node --experimental-strip-types --test integrated/frontend/tests/*.test.ts web/tests/*.test.ts
```

有意调整 API 或受源码摘要覆盖的文件后，审阅差异并同步导出：

```sh
python scripts/export-api-contract.py --write
python scripts/export-api-contract.py --check
```

## 核心兼容语义

1. **角色与边界**：只读客户端使用 `SUITE_READ_TOKEN`，先读取 `instance` / `capabilities`，再按能力拉取 `runtime` / `metrics` 或执行诊断（只读诊断目标须符合 `capabilities.dns_defaults`，越权目标返回 `403`）。管理接口与配置深链归管理员权限。
2. **新鲜度**：采样周期 5 秒，新鲜度上限 25 秒；超过 25 秒或时间异常返回 `503 / STALE_DATA`，采集器断开返回 `503 / UNAVAILABLE`。
3. **时间与指标**：数值时间戳统一为 Unix UTC 秒；无查询窗口 QPS 可为 `0`、命中率为 `null`，不可比较窗口均返回 `null`；两路 Unbound 指标不相加冒充入口总流量。
4. **追踪与幂等**：`X-Request-ID` 为 8–64 位合法字符（响应头与 `meta.request_id` 保持一致）；维护任务正文 `request_id` 为 32 位小写十六进制幂等编号，网络重试须复用。
5. **条件保存与确认语义**：文件保存使用 `expected_revision` / `If-Match`（冲突返回 `412`），维护任务预览使用 `expected_sha256`，两者独立。保存返回 `503 / SAVE_UNCONFIRMED` 时须重读核对再决定操作。
6. **兼容演进**：v1 既有字段类型与语义保持向后兼容，客户端应忽略未知新增字段；破坏性变更将启用新主版本。
