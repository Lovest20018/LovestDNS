# 源码分区与发布

LovestDNS 托管于 `https://github.com/Lovest20018/LovestDNS`，保留上游归属与固定来源记录。上游 DNS 核心版本锁定在 `packaging/upstream.lock.json`，独立组件版本锁定在 `packaging/components.lock.json`。

## 产品与运行代码

- `integrated/backend/`：Web/API 服务、管理员浏览器会话认证、配置并发版本控制与历史记录。`server.py` 组装 Flask 应用，`routes_config.py`、`routes_diagnostics.py`、`routes_queries.py`、`routes_devices.py`、`routes_filter.py` 与 `routes_system.py` 按领域拆分处理逻辑。
- `integrated/runtime/`：状态采集、受控维护任务、配置模板生成、查询记录与过滤状态管理，通过 `atomic_io.py` 执行原子文件落盘，通过 `ipc_server.py` 限制本地控制并发。
- `integrated/frontend/`：完整的 LovestDNS 前端项目（React + 严格 TypeScript + Vite），可直接使用 `npm ci` / `npm run build` / `npm run lint` 构建，或通过 `scripts/build-integrated-ui.py` 生成带来源清单的可核验产物。
- `web/`：保留冻结的独立基础服务检查点，集成后端继续复用其中的基础模块；`scripts/freeze-standalone.py` 校验 39 个逻辑文件及原始归档摘要。

## 部署与构建

- `install.py`：根目录公开安装入口，负责下载、校验并调用发行包内安装器，支持在线发行版与离线 `--package` 模式。
- `packaging/native/`：Debian systemd 安装、升级、回退与启动恢复实现（`install.py`、`runtime/`），支持事务日志、分阶段数据替换及实例级 `INTERNAL_PORT_BASE` 端口分配。
- `packaging/components/`：锁定组件构建与架构描述（`arch.py` 集中维护 amd64 / arm64 描述，当前官方发行包面向 Debian 12/13 amd64）。
- `packaging/integrated/` 与 `docker-compose.integrated.yaml`：源码构建的 Docker 集成部署入口。
- `scripts/`：前端组装、原生打包、契约导出、隐私扫描、版本校验及自动化测试脚本，详见 [脚本索引](../scripts/README.md)。
- 测试目录分别位于 `integrated/tests/`、`integrated/frontend/tests/`、`scripts/tests/` 与 `web/backend/tests/`、`web/tests/`。

## 发布产物与工作流

- `.github/workflows/integrated-check.yml`：推送 `main`、PR 或手动触发时执行冻结检查、版本一致性、契约校验、前后端测试、浏览器端到端测试及隔离容器验收（仅验证，不发布镜像）。
- `.github/workflows/privacy-check.yml`：检查公开分支、标签及可达历史中的敏感信息与私有地址。
- `.github/workflows/native-package.yml`：手动构建 Debian amd64 原生包并上传 Actions 产物（可选启用 `reviewed_dnscrypt`）。
- `.github/workflows/release.yml`：推送 `v<版本>` 标签后自动校验版本一致性、运行全套测试、构建并校验 Debian amd64 原生包，发布 GitHub Release（附 `lovestdns-native-debian-amd64.tar.gz`、同名 `.sha256` 与 `install.py`）。
- `.build/` 与本地临时构建产物不提交到 Git；真实配置、凭据、数据库、日志和现场记录禁止进入公开仓库。

安装包内的 `manifest.json` 记录载荷与组件来源。当前正式版为 `0.2.7`。前端构建清单绑定源码提交、干净工作区、锁定依赖与产物摘要；原生打包器要求前端来自同一提交的锁定依赖构建。使用已校验基础包刷新时保留继承组件字节、权限与来源记录。

`docs/` 仅维护当前正式版的使用、部署、API 契约（`docs/contracts/v1/`）与发行说明（`docs/releases/v0.2.7.md`）。
