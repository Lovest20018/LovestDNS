# 源码分区与发布

LovestDNS 托管于 `https://github.com/Lovest20018/LovestDNS`，保留上游归属与固定来源记录。静态 MosDNS 与离线规则种子分别锁定在 `packaging/mosdns-filter.lock.json` 和 `packaging/rules-seed.lock.json`，独立组件版本锁定在 `packaging/components.lock.json`。

## 产品与运行代码

- `integrated/backend/`：Web/API 服务、管理员浏览器会话认证、配置并发版本控制与历史记录。`server.py` 组装 Flask 应用，`routes_config.py`、`routes_diagnostics.py`、`routes_queries.py`、`routes_devices.py`、`routes_filter.py` 与 `routes_system.py` 按领域拆分处理逻辑。
- `integrated/runtime/`：状态采集、受控维护任务、配置模板生成、查询记录与过滤状态管理，通过 `atomic_io.py` 执行原子文件落盘，通过 `ipc_server.py` 限制本地控制并发。
- `integrated/frontend/`：完整的 LovestDNS 前端项目（React + 严格 TypeScript + Vite），可直接使用 `npm ci` / `npm run build` / `npm run lint` 构建，或通过 `scripts/build-integrated-ui.py` 生成带来源清单的可核验产物。

## 部署与构建

- `install.py`：根目录公开安装入口，负责下载、校验并调用发行包内安装器，支持在线发行版与离线 `--package` 模式。
- `packaging/native/`：Debian systemd 安装、升级、回退与启动恢复实现（`install.py`、`runtime/`），支持事务日志、分阶段数据替换及实例级 `INTERNAL_PORT_BASE` 端口分配。
- `packaging/components/`：锁定组件构建与架构描述（`arch.py` 集中维护 amd64 / arm64 描述，当前官方发行包面向 Debian 12/13 amd64）。
- `scripts/`：前端组装、原生打包、源码摘要、隐私扫描、版本校验及自动化测试脚本，详见 [脚本索引](../scripts/README.md)。
- 测试目录分别位于 `integrated/tests/`、`integrated/frontend/tests/`、`scripts/tests/`。

## 发布产物与工作流

- `.github/workflows/integrated-check.yml`：推送 `main`、PR 或手动触发时执行版本一致性检查、前后端测试、浏览器回归及组件兼容性验证。
- `.github/workflows/privacy-check.yml`：检查公开分支、标签及可达历史中的敏感信息与私有地址。
- `.github/workflows/native-package.yml`：手动构建 Debian amd64 原生包并上传 Actions 产物（可选启用 `reviewed_dnscrypt`）。
- `.github/workflows/release.yml`：推送 `v*` 标签后确认其指向 `main` 最新提交、运行集成与 Debian 安装回退测试。通过后用同一份已测包创建 GitHub Release 草稿，附原生包、安装器及各自的 SHA-256 文件。公开发布需单独确认。
- `.build/` 与本地临时构建产物不提交到 Git；真实配置、凭据、数据库、日志和现场记录禁止进入公开仓库。

安装包内的 `manifest.json` 记录载荷与组件来源。当前源码版本为 `1.0.1-rc.1`。前端构建清单绑定源码提交、干净工作区、锁定依赖与产物摘要；原生打包器要求前端来自同一提交的锁定依赖构建。使用已校验基础包刷新时保留继承组件字节、权限与来源记录。

`packaging/integrated/` 保留前端准备和审计工具。Docker 仅用于隔离编译独立组件。原生打包直接读取 `packaging/templates/` 和 `packaging/rules-seed/`。部署只需原生包和 systemd。
