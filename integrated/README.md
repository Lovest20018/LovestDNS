# LovestDNS 开发、构建与测试

当前源码版本为 `1.1.0-rc.1`。参见 [Debian 原生部署与运维](../docs/lovestdns-native-deployment.md) 与 [源码结构](../docs/project-layout.md)。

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

## 从源码构建原生包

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

- 打包器依据锁文件校验离线规则种子、组件与静态 MosDNS 过滤构建，并为五套目标 Python ABI 打入锁定版本离线 wheels，同时生成同名 `.sha256` 与包内 `manifest.json`。详见 [组件构建说明](../packaging/components/README.md) · [DNS 过滤使用说明](../docs/dns-filtering.md)。
- 已有同模板、同种子及同组件锁的原生基础包时，可使用 `scripts/refresh-native-package.py --base <原包> --base-sha256 <可信摘要> --frontend .build/integrated-web/dist --mosdns-filter .build/mosdns-filter --output <新包>` 仅刷新应用与前端（要求工作区干净且前端来自同一提交的 `npm ci` 构建；正式发行可附 `--release`）。
- 仅在带 `.lovestdns-test-instance` 标记的隔离测试实例上执行 `sudo python3 scripts/test-native-instance.py --instance validation --require-filter`。开始前关闭过滤并完成首次改密，按提示输入测试管理员密码，并保留同目录的 `fixture_session.py` 和 `filter_smoke.py`。脚本会临时切换拦截方式，核对 UDP/TCP 应答，并在过滤测试结束后恢复原设置。
