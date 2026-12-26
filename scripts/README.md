# 脚本索引

以下命令均从仓库根目录运行。Python 依赖见 [开发说明](../integrated/README.md)，原生包完整构建与安装流程见 [Debian 原生部署](../docs/lovestdns-native-deployment.md)。

## 构建、发布与清理

| 脚本 | 用途 |
| --- | --- |
| [build-integrated-ui.py](build-integrated-ui.py) | 从 `integrated/frontend/` 组装前端，执行锁定依赖安装、审计、严格 TypeScript、Vite 构建和 ESLint，输出 `.build/integrated-web/dist` 及来源清单 |
| [build-components.py](build-components.py) | 构建并校验锁定的 Redis、Unbound、DNSCrypt 独立组件包 |
| [build-native-package.py](build-native-package.py) | 将内置模板、规则种子、组件、前后端及离线 Python wheels 组装为 Debian amd64 原生包及 SHA-256 文件 |
| [refresh-native-package.py](refresh-native-package.py) | 基于已核验原生包刷新当前应用与前端，保留继承组件字节、权限与来源记录 |
| [build-dnscrypt-source.py](build-dnscrypt-source.py) | 按源码锁构建隔离的 DNSCrypt 源码候选 |
| [prepare-baseline.py](prepare-baseline.py) | 按 [baselines.json](baselines.json) 校验正式包，组件对比使用 `--components-only`，升级测试要求目标版本更高 |
| [extract-component-baseline.py](extract-component-baseline.py) | 从已校验原生包或组件包提取基线供组件兼容性验收 |
| [MosDNS 过滤扩展构建](../packaging/components/mosdns_filter.py) | 构建并校验冻结 MosDNS 源码上的过滤扩展 |
| [clean-build.py](clean-build.py) | 清理 `.build/` 中的本地临时产物与旧测试目录 |

清理前可用 `python scripts/clean-build.py --dry-run` 预览待删项；默认保留 `.build/py312-venv` 与 `.build/integrated-web/node_modules`，可用 `--no-keep-venv`、`--no-keep-web-deps` 一并移除。

## CI 与版本校验

| 脚本 | 用途 |
| --- | --- |
| [check-version-consistency.py](check-version-consistency.py) | 核对服务端、安装器与文档版本号一致性 |
| [check-public-privacy.py](check-public-privacy.py) | 扫描公开源码、暂存区或 Git 历史中的私有地址与敏感信息 |
| [test-dns-filter.py](test-dns-filter.py) | 验证真实 MosDNS 过滤扩展 |
| [test-cache-compatibility.py](test-cache-compatibility.py)、[test-dnscrypt-compatibility.py](test-dnscrypt-compatibility.py) | 候选组件的缓存和查询兼容性验收 |
| [test-control-capacity.py](test-control-capacity.py) | 独立运行的控制面并发与容量验收 |

日常代码验证命令：

```sh
python scripts/check-version-consistency.py
python scripts/check-public-privacy.py
python -m pytest integrated/tests scripts/tests -q
node --experimental-strip-types --test integrated/frontend/tests/*.test.ts
python scripts/build-integrated-ui.py
```

完整工作流定义见 [integrated-check.yml](../.github/workflows/integrated-check.yml)、[privacy-check.yml](../.github/workflows/privacy-check.yml)、[native-package.yml](../.github/workflows/native-package.yml) 与 [release.yml](../.github/workflows/release.yml)。

## 浏览器端到端测试

先构建集成前端，再执行下列脚本（使用临时回环 Flask 服务、合成数据与隔离 Chrome profile，可通过 `LOVESTDNS_TEST_PYTHON` 与 `LOVESTDNS_TEST_CHROME` 指定运行环境）：

| 浏览器脚本 | 覆盖范围 | 对应夹具 |
| --- | --- | --- |
| [test-console-navigation.mjs](test-console-navigation.mjs) | 导航结构、权限边界、任务深链、主题与响应式布局 | [console-navigation-fixture.py](console-navigation-fixture.py) |
| [test-home-console.mjs](test-home-console.mjs) | 首页概览、配置保存/应用/查询、维护与运行状态 | [home-console-fixture.py](home-console-fixture.py) |
| [test-query-records.mjs](test-query-records.mjs) | 查询记录、来源设备、分页、过滤与概览趋势回归 | [query-records-fixture.py](query-records-fixture.py) |
| [test-ui-optimization.mjs](test-ui-optimization.mjs) | 编辑器草稿、历史恢复、并发冲突、主题与移动端交互 | [ui-optimization-fixture.py](ui-optimization-fixture.py) |

公共 Chrome CDP 工具位于 [lib/cdp.mjs](lib/cdp.mjs)，脚本单元测试位于 [tests/](tests/)。

## 原生实例与运行验证

按需准备测试实例或真实 DNS 环境后运行，具体参数见各脚本 `--help` 及 [验证范围](../docs/verification.md)：

- [test-native-instance.py](test-native-instance.py)、[test-native-root-hints.py](test-native-root-hints.py)：验证命名原生测试实例与根提示更新。
- [validate-query-recording.py](validate-query-recording.py) 在隔离的 Linux 回环环境验证入口查询记录。使用 `--home <含冻结核心的目录> --root <新建结果目录> --soak-seconds 60` 可追加一分钟采集连续性试跑，默认不追加。需具备抓取回环包的权限。每秒发送一次合成 UDP 查询，下一次采样核对观察与落库增量。采集中断、会话变化、计数回退、丢弃、漏采或应答异常时停止，逐次证据保存在结果目录的 `continuity.jsonl`。此检查只覆盖被动采集链路，不能代替整机长稳或高负载验收。
- [check-home-dns.py](check-home-dns.py) 检查客户端 DNS 连通性。宿主机可用 `sudo lovestdnsctl health` 查看默认实例的健康状态。

## 专项压测与实验工具

保留可复现的性能压测、DNSCrypt 源码试验与 CacheDB 迁移辅助脚本（详见各脚本 `--help`）：

`python scripts/benchmark-query-analytics.py` 沿用原始负载。加 `--mixed` 可用缓存、过期缓存、不同上游、转发失败和无判定样本验证时段统计。两种模式都输出写入投递数、落库速率和队列余量。同一模式下比较版本，耗时反映本地数据库统计开销。

| 方向 | 脚本 |
| --- | --- |
| DNS 与查询统计基准 | `benchmark-dns.py`、`benchmark-query-analytics.py`、`report-dns-benchmark.py`、`test-home-dns.py` |
| DNSCrypt 延迟与源码实验 | `benchmark-dnscrypt.py`、`benchmark-dnscrypt-chain.py`、`benchmark-dnscrypt-cost.py`、`benchmark-dnscrypt-source.py`、`report-dnscrypt-chain.py`、`profile-dnscrypt.py` |
| DNSCrypt 诊断与隔离试验 | `build-dnscrypt-diagnostic.py`、`build-dnscrypt-native-trial.py`、`test-dnscrypt-native-trial.py`、`test-dnscrypt-source-function.py`、`test-dnscrypt-udp-runtime.py` |
| CacheDB 与 Redis 兼容工具 | `prepare-cachedb-upgrade.py`、`test-cachedb-case-upgrade.py`、`test-cachedb-history-replay.py`、`test-cachedb-timeout.py`、`test-cachedb-upgrade-rewarm.py`、`test-redis-persistence-upgrade.py` |
| 调度与接收分析 | `analyze-dns-receiver.py`、`diagnose-dns-scheduling.py`、`build-dnsperf-trace.py` |
| 实验辅助库与夹具 | `cachedb_case_compat.py`、`dns_*.py`、`dnsperf_trace.py` 及 [fixtures/](fixtures/) |
