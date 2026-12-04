# 源码分区与发布

LovestDNS 从原 `Lovest20018/PaoPaoDNS` fork 继续发布，更名后的地址为 `https://github.com/Lovest20018/LovestDNS`。保留原 fork 的 Git 历史和上游归属；`Lovest20018/PaoPaoDNS-WebUI` 是独立项目，本次不向它推送。上游版本固定在 `packaging/upstream.lock.json`，旧提交仍可用于核对原始源码。

## 产品与运行代码

`integrated/backend/` 负责 Web/API、浏览器认证、配置版本与历史。`server.py` 组装 Flask 服务，`routes_config.py`、`routes_diagnostics.py`、`routes_queries.py`、`routes_devices.py`、`routes_filter.py` 和 `routes_system.py` 按领域提供处理函数。`integrated/runtime/` 负责观测、维护任务、共享配置生成和应用记录，通过 `atomic_io.py` 持久化运行文件，通过 `ipc_server.py` 限制本地服务并发。

`integrated/frontend/` 是完整的 LovestDNS 前端项目，包含界面、类型与常量、严格 TypeScript 配置、Vite 配置、依赖清单和锁文件。可直接构建，也可使用 `scripts/build-integrated-ui.py` 复制到 `.build/integrated-web` 进行可核验构建。

`web/` 保留 `standalone-20261024` 原始检查点，集成后端继续复用其中的 Flask 基础服务。冻结清单和原 ZIP 由 `scripts/freeze-standalone.py` 校验 39 个逻辑文件。原有旧 CI 文件归档在 `packaging/legacy/`。

## 部署与构建

`install.py` 是部署者使用的公开入口，负责下载、核验并调用安装包。`packaging/native/install.py` 是包内的 systemd 安装/升级/回退实现，提供持久事务日志、分阶段数据替换及独立的启动恢复服务。`packaging/native/runtime/` 是原生进程管理适配器，支持实例级 `INTERNAL_PORT_BASE` 分配 CNAUTO 的四个内部端口。原生服务运行在 systemd 下，构建机通过 Docker 提取固定上游二进制及依赖。

`packaging/components/arch.py` 维护 amd64、arm64 的架构标识、musl 加载器、manylinux 平台及 ELF 机器码。组件和原生打包工具使用该描述，当前正式包仍采用锁定的 Debian amd64 组件及 wheels。

`packaging/integrated/` 和 `docker-compose.integrated.yaml` 保留 Docker 兼容部署。根目录的 `docker-compose-web.yaml`、`docker-compose.sidecar.yaml` 只用于旧独立 WebUI，不能当作 LovestDNS 的生产安装入口。

`scripts/` 存放前端组装、原生打包、契约导出及隔离验收，入口按用途列在 [scripts/README.md](../scripts/README.md)。测试代码分别位于 `integrated/tests/`、`integrated/frontend/tests/`、`scripts/tests/`，冻结版回归位于 `web/` 对应测试目录。Phase 0–3 的改进和后续边界见 [路线图](roadmap.md)。

## 发布产物与工作流

- `.github/workflows/integrated-check.yml`：推送 main、PR 或手工触发时验证；构建容器用于隔离验收，不发布镜像。
- `.github/workflows/native-package.yml` 手工构建原生包并保存 Actions artifact。可勾选 `reviewed_dnscrypt`，按源码锁构建并打入已审核的 DNSCrypt combined 变体。
- GitHub Release 使用 `v<版本>` 标签，包含 `lovestdns-native-debian-amd64.tar.gz` 和同名 `.sha256`。候选版本标记为 prerelease；不得把未验收的新构建覆盖为旧候选。
- `.build/` 和本地 `releases/` 产物不推送 Git，例外仅为原有冻结源码 ZIP。真实配置、密码、Token、数据、RDB、状态、历史、日志和截图不纳入源代码发布。

安装包内 `manifest.json` 记录载荷与组件来源。当前正式版为 `0.2.5`。前端构建清单绑定提交、干净工作区、固定依赖和源码摘要。原生打包器要求前端来自同一提交的锁定依赖构建。使用已校验基础包刷新时保留继承组件及依赖的字节和权限，并记录基础包与当前源码的来源。

当前使用文档留在 `docs/`，发行说明位于 `docs/releases/`；历史计划、候选记录和实验结果位于 `docs/archive/`，不再作为当前版本说明。旧 WebUI 冻结源码和原 ZIP 继续保留以支持兼容与来源核对。
