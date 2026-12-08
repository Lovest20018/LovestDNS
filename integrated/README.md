# LovestDNS 开发、构建与测试

当前正式版本为 `0.2.7`。支持 [Debian 原生 systemd 部署](../docs/lovestdns-native-deployment.md) 与源码构建的 [Docker 集成容器](../docs/lovestdns-pve-deployment.md)。[v1 API 提供方基线](../docs/contracts/v1/README.md) · [源码结构](../docs/project-layout.md) · [v0.2.7 发行说明](../docs/releases/v0.2.7.md)

## 架构摘要

- **前端（`integrated/frontend/`）**：独立 React + 严格 TypeScript + Vite 项目，支持直接构建或通过 `scripts/build-integrated-ui.py` 生成带来源清单的可核验构建。
- **后端（`integrated/backend/`）**：基于 Flask 按领域拆分的 Web 与 `/api/v1/` 服务，复用冻结在 `web/` 内的基础服务检查点（由 `scripts/freeze-standalone.py` 校验 39 个文件及原始归档摘要）。
- **运行时（`integrated/runtime/`）**：独立采集器、受控维护任务执行器、共享配置模板生成、查询记录 SQLite（WAL 有界存储）、来源设备管理与 DNS 过滤状态管理。
- **原生与容器封装**：`packaging/native/` 负责 Debian systemd 安装、升级、事务恢复与回退；`packaging/integrated/` 负责 Docker 镜像与容器进程监督。

## 本地开发与自动化校验

从仓库根目录执行：

```sh
pip install -r web/backend/requirements.txt -r integrated/tests/requirements.txt

# 核心守卫检查
python scripts/freeze-standalone.py
python scripts/check-version-consistency.py
python scripts/check-public-privacy.py
python scripts/export-api-contract.py --check

# 后端单元测试（独立版与集成版需分进程执行）
python -m pytest web/backend/tests -q
python -m pytest integrated/tests scripts/tests -q

# 前端单元测试与完整构建（含依赖审计、tsc、vite build、eslint）
node --experimental-strip-types --test integrated/frontend/tests/*.test.ts web/tests/*.test.ts
python scripts/build-integrated-ui.py
```

- 日常前端增量迭代可传 `python scripts/build-integrated-ui.py --reuse-dependencies` 复用 `.build/integrated-web/node_modules`，或直接在 `integrated/frontend/` 内运行 `npm ci` / `npm run build` / `npm run lint`。
- 前端开发预览可在 `.build/integrated-web` 设置 `SUITE_DEV_API_URL=http://127.0.0.1:8081` 后运行 `npm run dev -- --host 127.0.0.1 --port 5174`。
- 浏览器端到端测试（4 套 CDP 回归脚本）见 [脚本索引](../scripts/README.md#浏览器端到端测试)。

## Docker 集成版构建与隔离验收

在具备 Docker 的 Linux 主机上从仓库根目录执行：

```sh
cp .env.integrated.example .env
openssl rand -hex 32   # 填入 .env 的 WEB_UI_TOKEN，并按需调整端口与目录
nano .env

python3 scripts/build-components.py --output .build/components-bundle
python3 packaging/components/mosdns_filter.py --output .build/mosdns-filter
docker compose -f docker-compose.integrated.yaml build
docker compose -f docker-compose.integrated.yaml up -d
```

- MosDNS 过滤扩展使用 Go 1.27.3 构建；可通过 `python scripts/test-dns-filter.py --mosdns .build/mosdns-filter/mosdns-filter` 在 Linux 回环端口单独验证过滤扩展。
- 容器隔离验收（使用随机临时容器与卷，不占用宿主机 53 端口）：

```sh
docker build -f packaging/integrated/Dockerfile -t lovestdns:test .
python scripts/test-integrated-container.py --image lovestdns:test
```

CI 工作流 `.github/workflows/integrated-check.yml` 自动执行上述核心守卫、单元测试、浏览器端到端测试与容器隔离验收（仅验证，不推送公共镜像）。更多验证边界见 [验证范围](../docs/verification.md)。
