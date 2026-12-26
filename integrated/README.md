# LovestDNS 开发、构建与测试

当前源码版本为 `1.0.0`。参见 [Debian 原生部署](../docs/lovestdns-native-deployment.md) 与 [源码结构](../docs/project-layout.md)。

## 架构摘要

- **前端（`integrated/frontend/`）**：独立 React + 严格 TypeScript + Vite 项目，支持直接构建或通过 `scripts/build-integrated-ui.py` 生成带来源清单的可核验构建。
- **后端（`integrated/backend/`）**：基于 Flask 按领域拆分的 Web 与 `/api/v1/` 服务，内部请求依赖管理员会话，写入另需 CSRF 校验。
- **运行时（`integrated/runtime/`）**：独立采集器、受控维护任务执行器、共享配置模板生成、查询记录 SQLite（WAL 有界存储）、来源设备管理与 DNS 过滤状态管理。
- `packaging/native/` 负责 Debian systemd 服务、升级、恢复和回退。

## 本地开发与自动化校验

以下命令在仓库根目录执行。要复现正式版构建，请使用 `v1.0.0` 标签对应的源码。当前主线的组件兼容性检查使用[正式版基线](../docs/verification.md#原生安装升级和回退)。

```sh
pip install -r integrated/backend/requirements.txt -r integrated/tests/requirements.txt

# 核心守卫检查
python scripts/check-version-consistency.py
python scripts/check-public-privacy.py

# 后端单元测试
python -m pytest integrated/tests scripts/tests -q

# 前端单元测试与完整构建（含依赖审计、tsc、vite build、eslint）
node --experimental-strip-types --test integrated/frontend/tests/*.test.ts
python scripts/build-integrated-ui.py
```

- 日常前端增量迭代可传 `python scripts/build-integrated-ui.py --reuse-dependencies` 复用 `.build/integrated-web/node_modules`，或直接在 `integrated/frontend/` 内运行 `npm ci` / `npm run build` / `npm run lint`。
- 前端开发预览可在 `.build/integrated-web` 设置 `SUITE_DEV_API_URL=http://127.0.0.1:8081` 后运行 `npm run dev -- --host 127.0.0.1 --port 5174`。
- 浏览器端到端测试（4 套 CDP 回归脚本）见 [脚本索引](../scripts/README.md#浏览器端到端测试)。
