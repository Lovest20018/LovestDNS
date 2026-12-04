# 脚本索引

以下命令均从仓库根目录运行。Python 依赖见 [开发说明](../integrated/README.md)，原生包的完整构建与安装流程见 [Debian 原生部署](../docs/lovestdns-native-deployment.md)。

## 构建、发布与清理

| 脚本 | 用途 |
| --- | --- |
| [build-integrated-ui.py](build-integrated-ui.py) | 从独立的 `integrated/frontend/` 组装前端，执行锁定依赖安装、审计、严格 TypeScript、Vite 构建和 ESLint，输出 `.build/integrated-web/dist` 及来源清单 |
| [build-components.py](build-components.py) | 构建校验锁定的 Redis、Unbound、DNSCrypt 独立组件包 |
| [build-native-package.py](build-native-package.py) | 将上游核心、组件、前后端及 Python wheels 组装为离线 Debian amd64 包及 SHA-256 文件 |
| [refresh-native-package.py](refresh-native-package.py) | 以已核验的原生包为基础更新当前应用，保留继承组件字节、权限及来源 |
| [build-dnscrypt-source.py](build-dnscrypt-source.py) | 按源码锁构建隔离的 DNSCrypt 源码候选 |
| [extract-component-baseline.py](extract-component-baseline.py) | 提取固定上游二进制供组件兼容性验收 |
| [MosDNS 过滤扩展构建](../packaging/components/mosdns_filter.py) | 构建和校验冻结 MosDNS 源码上的过滤扩展 |
| [clean-build.py](clean-build.py) | 清理 `.build/` 中的本地产物与旧测试目录 |

执行清理前，可以用 `python scripts/clean-build.py --dry-run` 查看所有待删除项。默认保留 `.build/py312-venv` 和 `.build/integrated-web/node_modules`，可分别使用 `--no-keep-venv` 和 `--no-keep-web-deps` 删除它们。清理范围包含其余本地构建产物、归档、日志和测试输出，需保留的产物应先移出 `.build/`。运行时应避免与其他正在使用该目录的构建或测试重叠。

## CI 与契约验证

| 脚本 | 用途 |
| --- | --- |
| [freeze-standalone.py](freeze-standalone.py) | 核对冻结独立版的 39 个文件和原始源码 ZIP |
| [check-version-consistency.py](check-version-consistency.py) | 核对应用、安装入口、契约清单与文档版本 |
| [check-public-privacy.py](check-public-privacy.py) | 扫描 HEAD 的公开源码，也支持暂存区及历史扫描 |
| [export-api-contract.py](export-api-contract.py) | 生成或校验 v1 OpenAPI、合成响应样本及源码摘要 |
| [test-integrated-container.py](test-integrated-container.py) | 使用隔离容器验收运行、重启、配置历史和 DNS 协议 |
| [test-dns-filter.py](test-dns-filter.py) | 验证实际 MosDNS 过滤扩展 |
| [test-cache-compatibility.py](test-cache-compatibility.py)、[test-dnscrypt-compatibility.py](test-dnscrypt-compatibility.py) | CI 候选组件的缓存和查询兼容性验收 |
| [test-control-capacity.py](test-control-capacity.py) | 独立运行的容量与管理接口验收 |

日常代码验证命令如下。

```sh
python scripts/freeze-standalone.py
python scripts/check-version-consistency.py
python scripts/check-public-privacy.py
python scripts/export-api-contract.py --check
python -m pytest web/backend/tests -q
python -m pytest integrated/tests scripts/tests -q
node --experimental-strip-types --test integrated/frontend/tests/*.test.ts web/tests/*.test.ts
python scripts/build-integrated-ui.py
```

完整工作流见 [integrated-check.yml](../.github/workflows/integrated-check.yml) 和 [native-package.yml](../.github/workflows/native-package.yml)。

## 浏览器端到端测试

先构建集成前端，再执行下列脚本。测试使用临时回环 Flask 服务、合成数据和隔离的 Chrome profile，证据写入 `.build/`。可用 `LOVESTDNS_TEST_PYTHON` 指定 Python，使用 `LOVESTDNS_TEST_CHROME` 指定 Chrome。

| 浏览器脚本 | 覆盖范围 | 对应夹具 |
| --- | --- | --- |
| [test-console-navigation.mjs](test-console-navigation.mjs) | 共享导航、权限、任务跳转、主题、别名及响应式布局 | [console-navigation-fixture.py](console-navigation-fixture.py) |
| [test-home-console.mjs](test-home-console.mjs) | 首页、配置保存/应用/查询、维护及运行状态 | [home-console-fixture.py](home-console-fixture.py) |
| [test-query-records.mjs](test-query-records.mjs) | 查询记录、设备、分页、过滤及回归布局 | [query-records-fixture.py](query-records-fixture.py) |
| [test-ui-optimization.mjs](test-ui-optimization.mjs) | 编辑器、历史、并发修改、主题及移动端操作 | [ui-optimization-fixture.py](ui-optimization-fixture.py) |

公共 Chrome 启动配置位于 [lib/cdp.mjs](lib/cdp.mjs)，Python 单测位于 [tests/](tests/)。

## 原生实例与运行验证

这些入口需要根据其参数准备测试实例、实际 DNS 服务或合成采集环境。执行方式和运行边界见各脚本的 `--help` 及 [验证说明](../docs/verification.md)。

- [test-native-instance.py](test-native-instance.py)、[test-native-root-hints.py](test-native-root-hints.py) 验证原生实例与根提示数据更新。
- [validate-query-recording.py](validate-query-recording.py) 验证入口查询记录。
- [check-home-dns.py](check-home-dns.py)、[paopaodns-health-snapshot.py](paopaodns-health-snapshot.py) 检查客户端 DNS 与运行状态。

## 历史性能试验与专项工具

这些程序保留可复现实验方法，历史结果位于 [docs/archive/](../docs/archive/)。

| 方向 | 脚本 |
| --- | --- |
| DNS 与查询统计基准 | `benchmark-dns.py`、`benchmark-query-analytics.py`、`report-dns-benchmark.py`、`test-home-dns.py` |
| DNSCrypt 延迟、成本和源码实验 | `benchmark-dnscrypt.py`、`benchmark-dnscrypt-chain.py`、`benchmark-dnscrypt-cost.py`、`benchmark-dnscrypt-source.py`、`report-dnscrypt-chain.py`、`profile-dnscrypt.py` |
| DNSCrypt 诊断候选与原生/容器试验 | `build-dnscrypt-container-trial.py`、`build-dnscrypt-diagnostic.py`、`build-dnscrypt-native-trial.py`、`test-dnscrypt-native-trial.py`、`test-dnscrypt-source-function.py`、`test-dnscrypt-udp-runtime.py` |
| CacheDB 与 Redis 迁移 | `prepare-cachedb-upgrade.py`、`test-cachedb-case-upgrade.py`、`test-cachedb-history-replay.py`、`test-cachedb-timeout.py`、`test-cachedb-upgrade-rewarm.py`、`test-redis-persistence-upgrade.py` |
| 调度、接收与性能跟踪 | `analyze-dns-receiver.py`、`diagnose-dns-scheduling.py`、`build-dnsperf-trace.py` |
| Python 实验库 | `cachedb_case_compat.py`、`dns_capture.py`、`dns_cpu.py`、`dns_lab.py`、`dns_scheduler_trace.py`、`dns_scheduling.py`、`dns_seed.py`、`dnsperf_trace.py`、`dnsperf-trace.inc` |

独立的 DoH、历史回放、UDP 压测及 DNSCrypt 容器夹具位于 [fixtures/](fixtures/)。
