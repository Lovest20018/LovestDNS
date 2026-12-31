# LovestDNS 前端依赖与构建来源

LovestDNS 前端源码、严格 TypeScript 配置、`package.json` 与 `package-lock.json` 位于 `integrated/frontend/`，可直接在目录内执行 `npm ci`、`npm run build` 和 `npm run lint`。

## 可核验构建流程

`scripts/build-integrated-ui.py` 将前端复制到 `.build/integrated-web`，依次执行 `npm ci`、完整依赖安全审计、TypeScript 编译、Vite 打包与 ESLint 检查。本地正式构建与 GitHub Actions 使用同一套锁文件和审计规则。审计服务异常、运行依赖告警或未放行的开发依赖告警都会中止构建。

`--reuse-dependencies` 仅用于本地开发迭代，复用已有 `node_modules` 并跳过依赖安装与审计；原生发行包构建不接受该模式产物。

## 依赖审计策略

- 审计仅放行锁定开发依赖 `picomatch 4.0.7` 对应的 [GHSA-fc5q-39xc-vjpf](https://github.com/advisories/GHSA-fc5q-39xc-vjpf)，且校验所有受影响节点均属于开发依赖、传递链全部源自该公告。构建来源清单的 `accepted_build_advisories` 字段会记录放行情况；上游修复后应升级锁文件并移除例外。
- 开发工具链通过 `overrides` 将 `minimatch` 固定在 `11.0.31`（配合 `cross-spawn 7.1.2`）以消除 [GHSA-g3hv-75wg-m249](https://github.com/advisories/GHSA-g3hv-75wg-m249) 等已知构建依赖告警，同时避免回退 ESLint 与 TypeScript 主版本；待上游工具链自带安全版本后可移除覆盖项。

## 来源清单校验

构建产物附带 `build-manifest.json`，记录锁文件摘要、Node 版本、Git 提交与工作区状态、源文件摘要集合以及构建产物摘要。原生打包器在组装安装包前强制核对：仅接受干净提交上经完整 `npm ci` 构建且与当前源码完全一致的前端产物。
